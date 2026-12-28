"""Tab events -> the open Hermes chat, through a kanban wake.

The webhook transport of ``hermes_events`` needs Hermes' webhook platform, which is
off (the desktop serves its chat through the gateway as platform ``local``).
Measured 2026-11-24: a kanban task subscribed to the live local chat with
``--delivery-mode wake`` and then completed drops "[kanban] Task ... completed"
into that chat and starts a turn. pr-watch uses the same path.

This module keeps everything of ``HermesEventsPublisher`` (event-log tail,
normalizer, cursor, recursion-guard stamping) and swaps only delivery:

- Only tabs linked to a Work Item wake Hermes. An unlinked tab (Avulso, this kind
  of dev session) is logged and skipped.
- Events are coalesced: the first one opens a window of ``coalesce_s``; at its
  end, one card carries every tab that changed (latest event per tab). Each wake
  is a paid Hermes turn, so ten tabs finishing together cost one turn, not ten.
- No live local chat: the batch is dropped with a note in ``last_error``. The
  woken turn re-reads live state anyway, so a lost wake costs latency, not data.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import time
from pathlib import Path

from terminal import work_items
from terminal.hermes_events import HermesEventsPublisher, _parse_iso as _iso_ts

COALESCE_S = 45.0
SUMMARY_MAX = 195  # measured: the chat cuts "Result: ..." at 200 chars; the full lines go in the body
HERMES_TURN_MAX_S = 6 * 3600.0  # a Hermes prompt older than this did not cause this finish
STALE_CURSOR_S = 600.0
CREATE_NO_WINDOW = 0x08000000  # the app is a GUI process: no console flash per call


def hermes_home() -> Path:
    home = os.environ.get("HERMES_HOME")
    if home:
        return Path(home)
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "hermes"


def hermes_exe(home: Path) -> Path:
    return home / "hermes-agent" / "venv" / "Scripts" / "hermes.exe"


def live_local_chat(home: Path) -> str | None:
    """The desktop chat Caio has open: the most recent local session not ended."""
    db = home / "state.db"
    if not db.exists():
        return None
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    try:
        row = con.execute(
            "select id from sessions where source='local' and ended_at is null "
            "order by coalesce(last_activity_at, started_at) desc limit 1").fetchone()
    finally:
        con.close()
    return row[0] if row else None


def _run_hermes(exe: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    return subprocess.run([str(exe), "kanban", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=90, env=env,
                          creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)


def kanban_wake(home: Path, chat_id: str, title: str, body: str, summary: str,
                runner=_run_hermes) -> tuple[bool, str]:
    exe = hermes_exe(home)
    created = runner(exe, "create", title, "--body", body)
    task_id = next((w for w in (created.stdout or "").split() if w.startswith("t_")), None)
    if not task_id:
        return False, "kanban create failed: " + ((created.stdout or "") + (created.stderr or ""))[-200:]
    sub = runner(exe, "notify-subscribe", task_id, "--platform", "local", "--chat-id", chat_id,
                 "--chat-type", "dm", "--delivery-mode", "wake")
    if sub.returncode != 0:
        runner(exe, "complete", task_id, "--summary", "subscribe failed")
        return False, "kanban notify-subscribe failed: " + ((sub.stdout or "") + (sub.stderr or ""))[-200:]
    done = runner(exe, "complete", task_id, "--summary", summary)
    if done.returncode != 0:
        return False, "kanban complete failed: " + ((done.stdout or "") + (done.stderr or ""))[-200:]
    return True, task_id


_WHAT = {
    "task_completed": "terminou o turno",
    "permission_requested": "pediu permissão",
    "process_exited": "o processo saiu",
}


class KanbanEventsPublisher(HermesEventsPublisher):
    def __init__(self, *, home: Path | None = None, coalesce_s: float = COALESCE_S,
                 poll_interval_s: float = 10.0, chat_finder=None, waker=None, clock=time.time):
        # The parent wants a webhook secret it will never use here.
        super().__init__("kanban-transport-has-no-secret", poll_interval_s=poll_interval_s)
        self._home = home or hermes_home()
        self._coalesce_s = coalesce_s
        self._chat_finder = chat_finder or (lambda: live_local_chat(self._home))
        self._waker = waker or (lambda chat, title, body, summary:
                                kanban_wake(self._home, chat, title, body, summary))
        self._clock = clock
        self._pending: dict[str, dict] = {}
        self._last_finish: dict[str, float] = {}
        self._pending_since: float | None = None
        self._n_wakes = 0
        self._n_unlinked = 0
        self._last_wake: str | None = None
        # A cursor left by the old webhook transport (or a long shutdown) would replay
        # hours of turns as one giant card. Events older than this are history.
        now = self._clock()
        if self._cursor.get("last_ts", 0.0) < now - STALE_CURSOR_S:
            self._cursor["last_ts"] = now
            self._cursor["recent_ids"] = {}

    def status(self) -> dict:
        out = super().status()
        out["transport"] = "kanban"
        out["counters"]["wakes"] = self._n_wakes
        out["counters"]["unlinked_skipped"] = self._n_unlinked
        out["pending"] = len(self._pending)
        out["last_wake"] = self._last_wake
        return out

    def _stamp_guard_fields(self, event: dict) -> None:
        """``hermes_initiated`` by order, not by a 120s age: a /pr-review turn runs
        far longer. The finish answers Hermes when Hermes' last prompt to that tab
        came after the tab's previous finish."""
        super()._stamp_guard_fields(event)
        key = event.get("session_key")
        event_ts = _iso_ts(event.get("ts"))
        write_ts = self._journal_last_write_ts.get(key) if self._journal_cache_ok else None
        prev_finish = self._last_finish.get(key, 0.0)
        event["hermes_initiated"] = bool(
            write_ts is not None and event_ts is not None
            and prev_finish < write_ts <= event_ts and event_ts - write_ts < HERMES_TURN_MAX_S)
        if event.get("event_type") == "task_completed" and event_ts is not None:
            self._last_finish[key] = event_ts

    def _health_ready(self) -> bool:
        # Delivery is checked at flush; the event log is always readable.
        return True

    def _publish_one(self, event: dict) -> str:
        if not event.get("work_item_id"):
            self._n_unlinked += 1
            return "skip_bad"
        if self._pending_since is None:
            self._pending_since = self._clock()
        # Latest event per tab wins: "ran, asked, finished" is one line, the last.
        self._pending[event["session_key"]] = event
        return "sent"

    def tick(self) -> None:
        super().tick()
        self.flush_due()

    def _quiet_s(self) -> float:
        return 0 if self._pending else super()._quiet_s()   # a batch is waiting for its 45 s

    def flush_due(self, force: bool = False) -> bool:
        if not self._pending or self._pending_since is None:
            return False
        if not force and self._clock() - self._pending_since < self._coalesce_s:
            return False
        events = list(self._pending.values())
        self._pending, self._pending_since = {}, None
        try:
            chat = self._chat_finder()
        except Exception as exc:
            self._last_error = f"chat lookup failed: {exc.__class__.__name__}"[:200]
            return False
        if not chat:
            self._last_error = f"no live Hermes chat; dropped {len(events)} event(s)"
            return False
        title, body, summary = self._card(events)
        try:
            ok, detail = self._waker(chat, title, body, summary)
        except Exception as exc:
            ok, detail = False, f"{exc.__class__.__name__}: {exc}"
        if ok:
            self._n_wakes += 1
            self._last_wake = detail
        else:
            self._last_error = str(detail)[:200]
        return ok

    def _card(self, events: list[dict]) -> tuple[str, str, str]:
        try:
            store = work_items.load_store()
        except Exception:
            store = {}
        items = {it.get("id"): it for it in store.get("items", []) if isinstance(it, dict)}
        links = store.get("session_links", {}) if isinstance(store, dict) else {}
        groups = {v.get("wi_id"): v.get("group_name") for v in links.values() if isinstance(v, dict)}
        lines, short = [], []
        for ev in sorted(events, key=lambda e: e.get("ts") or ""):
            wi = items.get(ev.get("work_item_id")) or {}
            name = " ".join(str(wi.get("title") or ev.get("work_item_id")).split())[:80]
            what = _WHAT.get(ev.get("event_type"), ev.get("event_type") or "?")
            if ev.get("event_type") == "permission_requested" and ev.get("tool_name"):
                what += f" ({ev['tool_name']})"
            if ev.get("status") == "error":
                what += ", com erro"
            mine = " (resposta a prompt seu)" if ev.get("hermes_initiated") else ""
            group = groups.get(ev.get("work_item_id")) or "?"
            lines.append(f"- {name} [{group}] aba {ev.get('session_key')}: {what}{mine}")
            short.append(f"{name[:40]}: {what}{' (seu)' if mine else ''}")
        title = f"[abas] {len(events)} aba(s) mudaram"
        body = "\n".join(lines)
        summary = "; ".join(short)
        if len(summary) > SUMMARY_MAX:
            summary = summary[:SUMMARY_MAX - 1] + "…"
        return title, body, summary
