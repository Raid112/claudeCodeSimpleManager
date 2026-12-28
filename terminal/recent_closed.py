"""
Recently closed tabs, for the sidebar's "Fechados recentemente" (revive a tab with --resume).

One small JSON file under get_data_dir(): {"tabs": [record, ...]}, newest first. A record is
what the frontend knows about a tab when it closes it (group_name, path, terminal_type,
claude_session_id, agent_session_id, session_key, custom_name, wi_id, last_message_time) plus
`id` and `closed_at` stamped here. Kept 24h; pruned on every read and write.

Done tasks are NOT copied here: the sidebar reads them from work_items (closed_at).
PowerShell tabs are not recorded (nothing to resume).
"""

import json
import os
import threading
import time
import uuid
from pathlib import Path

from terminal.files import file_sig
from terminal.hook_state import get_data_dir

KEEP_S = 24 * 3600
MAX_TABS = 60
_FIELDS = ("group_name", "path", "terminal_type", "claude_session_id", "agent_session_id",
           "session_key", "custom_name", "wi_id", "last_message_time")
_MUTEX = globals().get("_MUTEX") or threading.RLock()  # kept across a soft reload


def _path() -> Path:
    return get_data_dir() / "recent_closed.json"


def sig() -> tuple | None:
    """Identifies the file's current version (terminal/ws_server.py compares it)."""
    return file_sig(_path())


def _load() -> list[dict]:
    try:
        with open(_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, OSError, ValueError):
        return []
    tabs = data.get("tabs") if isinstance(data, dict) else None
    return [t for t in tabs if isinstance(t, dict)] if isinstance(tabs, list) else []


def _save(tabs: list[dict]) -> None:
    p = _path()
    tmp = p.with_name(f"{p.stem}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"tabs": tabs}, f, ensure_ascii=False)
        for attempt in range(10):
            try:
                os.replace(tmp, p)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _fresh(tabs: list[dict], now: float) -> list[dict]:
    return [t for t in tabs if (t.get("closed_at") or 0) >= now - KEEP_S][:MAX_TABS]


def _same_session(a: dict, b: dict) -> bool:
    for k in ("agent_session_id", "claude_session_id", "session_key"):
        if a.get(k) and a.get(k) == b.get(k):
            return True
    return False


def record(tab: dict, now: float | None = None) -> dict | None:
    """Store a tab that just closed. A newer close of the same session replaces the older
    record. Returns the stored record, or None when there is nothing to revive."""
    if not isinstance(tab, dict):
        return None
    if (tab.get("terminal_type") or "claude") == "powershell":
        return None
    if not tab.get("path"):
        return None
    now = time.time() if now is None else now
    rec = {k: tab.get(k) for k in _FIELDS}
    rec["terminal_type"] = rec["terminal_type"] or "claude"
    rec["id"] = uuid.uuid4().hex[:12]
    rec["closed_at"] = now
    with _MUTEX:
        tabs = [t for t in _load() if not _same_session(t, rec)]
        _save(_fresh([rec] + tabs, now))
    return rec


def list_tabs(now: float | None = None) -> list[dict]:
    """Records of the last 24h, newest first. Rewrites the file only when it pruned."""
    now = time.time() if now is None else now
    with _MUTEX:
        tabs = _load()
        fresh = _fresh(tabs, now)
        if len(fresh) != len(tabs):
            _save(fresh)
    return fresh


def forget(rec_id: str) -> bool:
    """Drop one record (it was revived). True when something was removed."""
    if not rec_id:
        return False
    with _MUTEX:
        tabs = _load()
        kept = [t for t in tabs if t.get("id") != rec_id]
        if len(kept) == len(tabs):
            return False
        _save(kept)
    return True
