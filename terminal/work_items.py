"""
WorkItems data layer — snapshot + two logs. Pure stdlib, no webview dependency.

Three files under get_data_dir() (%LOCALAPPDATA%\\ClaudeManager), mirroring the
style of hook_state.py (module functions, atomic temp+os.replace writes):

- work_items.json  : snapshot {version, items[], session_links{}}. Rewritten on change. Never expires.
- work_log.jsonl   : append, one line per work-item action. Low volume. Never expires.
- events/events-YYYY-MM-DD-<session_key>.jsonl : append, one line per hook event. One file PER
  session_key (the stable, tab-lifetime manager identity — see terminal/hook_state.py) per day
  (Windows append is NOT atomic across processes — each hook is a separate main.py process, so a
  shared file loses lines). Per-session partitioning removes contention BETWEEN sessions; it does not
  fix contention WITHIN one session if Claude fires parallel tool-call hooks (concurrent PreToolUse
  processes append to the same file → burst line loss). Accepted: later audit tolerates a dropped
  line in a burst; no cross-process lock for a best-effort metadata log. Retained 60 days.

  Keyed by session_key rather than the provider claude_session_id because the latter is mutable
  (the user swaps it under the same tab via /clear or /resume) — session_key survives that swap
  with no migration needed. claude_session_id still rides along as a field on every record.
  Records written before this rekey use the old shape ({ts, session, event, tool}); read_events
  normalizes those on read (see _normalize_event) instead of migrating the files.

The session<->work-item link lives in session_links here, NOT in
sessions.json — that file is rewritten wholesale by the frontend every 10s and would clobber them.
session_links is keyed by whatever the frontend passed to link() — today that's
claude_session_id for claude terminals (see app.js sessionLinkKeyOf) and session_key for other
providers. Joins against the event log must therefore try both normalized fields.
"""

import os
import re
import json
import time
import uuid
import marshal
import functools
import threading
from pathlib import Path
from datetime import datetime, timedelta, timezone

from terminal.files import ensure_dir, file_sig, open_append
from terminal.hook_state import get_data_dir

SCHEMA_VERSION = 1
_SORT_STEP = 1000.0

# Every mutator below is load_store() -> mutate -> save_store(), and save_store rewrites the
# WHOLE file. Two of them interleaving means the slower one's stale snapshot wins and the
# other's change silently disappears -- e.g. the wake poll (a timer, not a click) landing on
# top of the item the user just completed. One process-wide RLock serializes the whole
# read-modify-write, and is reentrant so a mutator may call another.
_MUTEX = globals().get("_MUTEX") or threading.RLock()  # kept across a soft reload


# The SDK instance (main.py --sdk) runs beside the normal one and shares this store, so the
# outermost mutator also holds a byte lock on work_items.lock across processes. Best effort:
# if the lock cannot be taken in 5 s the write goes ahead as before (process lock only).
_XLOCK = globals().get("_XLOCK") or {"depth": 0, "fh": None}


def _xlock_acquire():
    try:
        import msvcrt
        fh = open(get_data_dir() / "work_items.lock", "a+b")
    except Exception:
        return None
    deadline = time.monotonic() + 5.0
    while True:
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return fh
        except OSError:
            if time.monotonic() > deadline:
                fh.close()
                return None
            time.sleep(0.02)


def _xlock_release(fh) -> None:
    if fh is None:
        return
    try:
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    except Exception:
        pass
    try:
        fh.close()
    except Exception:
        pass


def _serialized(fn):
    """Run `fn` holding the store lock (and, outermost, the cross-process one). On every
    function that writes work_items.json."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _MUTEX:
            outer = _XLOCK["depth"] == 0
            if outer:
                _XLOCK["fh"] = _xlock_acquire()
            _XLOCK["depth"] += 1
            try:
                return fn(*args, **kwargs)
            finally:
                _XLOCK["depth"] -= 1
                if outer:
                    fh, _XLOCK["fh"] = _XLOCK["fh"], None
                    _xlock_release(fh)
    return wrapper


# ---------- paths ----------
def _store_path() -> Path:
    return get_data_dir() / "work_items.json"


def _work_log_path() -> Path:
    return get_data_dir() / "work_log.jsonl"


def _events_dir() -> Path:
    return ensure_dir(get_data_dir() / "events")


def _event_partitions() -> list[str]:
    """Paths of every event partition (glob without the regex and the per-name stat)."""
    root = str(_events_dir())
    try:
        with os.scandir(root) as it:
            return [os.path.join(root, e.name) for e in it
                    if e.name.startswith("events-") and e.name.endswith(".jsonl")]
    except OSError:
        return []


def _event_file(session_key: str, ts: float) -> Path:
    day = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")  # LOCAL time (daily reasons in local days)
    return _events_dir() / f"events-{day}-{session_key}.jsonl"


# ---------- atomic write (same pattern as hook_state._atomic_write) ----------
def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.stem}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        # Windows: os.replace falha com PermissionError enquanto outro handle (um leitor
        # sem o lock) está com o destino aberto. Tenta de novo um pouco antes de desistir.
        for attempt in range(10):
            try:
                os.replace(tmp, path)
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


_LOAD_FAILED = "_load_failed"


def _empty_store() -> dict:
    return {"version": SCHEMA_VERSION, "items": [], "session_links": {}}


# ---------- snapshot ----------
# The parsed store of the last file version seen: (path, file_sig, marshalled data). Readers
# far outnumber writers, and marshal gives each caller its own copy to mutate for a fraction
# of what reading and parsing the file again costs. The blob is made here from JSON this
# process parsed and lives only in memory: marshal never sees bytes from disk or the network.
_STORE_CACHE: tuple | None = None


def store_sig() -> tuple | None:
    """Changes when work_items.json changes (None: no file)."""
    return file_sig(_store_path())


def load_store() -> dict:
    global _STORE_CACHE
    path, sig = str(_store_path()), store_sig()   # sig before the read: see hook_state.read_state
    cached = _STORE_CACHE
    if cached is not None and sig is not None and cached[0] == path and cached[1] == sig:
        return marshal.loads(cached[2])
    data = _read_store()
    if sig is not None and not data.get(_LOAD_FAILED):
        try:
            _STORE_CACHE = (path, sig, marshal.dumps(data))
        except ValueError:
            _STORE_CACHE = None
    return data


def _read_store() -> dict:
    try:
        with open(_store_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return _empty_store()
    except (json.JSONDecodeError, OSError):
        # Arquivo existe mas não deu pra ler (replace concorrente, lock do Windows). Leitor
        # recebe vazio como antes, mas o marcador impede que um mutador salve esse vazio
        # por cima do store real — antes isso apagava todos os itens e links.
        store = _empty_store()
        store[_LOAD_FAILED] = True
        return store
    # forward-compat backfill
    data.setdefault("version", SCHEMA_VERSION)
    data.setdefault("items", [])
    data.setdefault("session_links", {})
    for it in data["items"]:
        it.setdefault("workflow_state", "active")
        it.setdefault("waiting_since", None)
        _migrate_item_archived(it)
    _migrate_numbers(data)
    for entry in data["session_links"].values():
        # A link only ever got archived_before_waiting because set_waiting() used to
        # cascade onto links. Waiting is a render-time partition now, so restore the
        # flag the user actually set and drop the bookkeeping.
        entry.pop("archived_before_waiting", None)
        # Aba não tem estado próprio: ela segue o estado da task (ativa → barra, aguardando
        # → sidebar, concluída → fechada). O antigo "aba escondida" some na leitura.
        entry.pop("archived", None)
    return data


def _migrate_item_archived(it: dict) -> None:
    """Collapse the old item-level `archived` flag into workflow_state.

    "Archived" and "waiting" were two names for one thing (park it, I have nothing to do
    until something comes back), with different side effects -- which is why the same item
    could be hidden in two places and why bridge.py needed archived-insensitive joins.
    An item that carried archived becomes `waiting`; the field is dropped. Idempotent: a
    no-op once migrated, so it can live in load_store()."""
    if "archived" not in it:
        return
    was_archived = bool(it.pop("archived"))
    if was_archived and not it.get("done") and it.get("workflow_state") != "waiting":
        it["workflow_state"] = "waiting"
        it["waiting_since"] = it.get("waiting_since") or time.time()


def save_store(store: dict) -> None:
    if store.get(_LOAD_FAILED):
        raise OSError("work_items.json não pôde ser lido; recusando sobrescrever com store vazio")
    _atomic_write(_store_path(), json.dumps(store, ensure_ascii=False, indent=2))


def list_items() -> list[dict]:
    return load_store()["items"]


def _find(store: dict, wi_id: str) -> dict | None:
    return next((it for it in store["items"] if it["id"] == wi_id), None)


DESCRIPTION_MAX = 4000

# Short numbers the user can say out loud ("CM-4", "tarefa 4"). Stored on the item when it is
# created and never reused, so a number written in a plan or a doc keeps naming the same task
# after it is reordered, parked, completed or reopened. Priority is sort_order, not the number.
REF_PREFIX = "CM"
# Project a task belongs to: a name (a folder under the projects dir), or PROJECT_NONE for "decided:
# outside any project". None (no key, or null) is the third state: not linked yet.
PROJECT_NONE = "-"
PROJECT_MAX = 80
JIRA_KEY_RE = re.compile(r"[A-Z][A-Z0-9]*-\d+")
_REF_RE = re.compile(rf"(?:{REF_PREFIX}\s*-?\s*)?(\d{{1,6}})", re.IGNORECASE)


def _is_open(it) -> bool:
    return isinstance(it, dict) and not it.get("done") and not it.get("merged_into")


def _positional_numbers(items: list[dict]) -> dict[str, int]:
    """The numbering before numbers were stored: open items, active 1..N by sort_order, then
    the waiting ones. Only the one-time migration uses it, so the numbers the user already
    knows stay the same."""
    open_items = sorted((it for it in items if _is_open(it)), key=lambda it: it.get("sort_order", 0))
    ordered = ([it for it in open_items if it.get("workflow_state") != "waiting"]
               + [it for it in open_items if it.get("workflow_state") == "waiting"])
    return {it["id"]: n for n, it in enumerate(ordered, start=1)}


def _migrate_numbers(store: dict) -> None:
    """Give every open item a stored number. The first time (no next_number yet) the current
    positional numbers are frozen; after that an open item without one (a done item from
    before the migration, reopened) takes the next. Idempotent, so it lives in load_store()."""
    items = [it for it in store["items"] if isinstance(it, dict) and not it.get("merged_into")]
    if "next_number" not in store:
        frozen = _positional_numbers(items)
        for it in items:
            if it["id"] in frozen:
                it["number"] = frozen[it["id"]]
        store["next_number"] = max(frozen.values(), default=0) + 1
    for it in sorted((it for it in items if _is_open(it) and not isinstance(it.get("number"), int)),
                     key=lambda it: it.get("sort_order", 0)):
        _take_number(store, it)


def _take_number(store: dict, it: dict) -> None:
    if "next_number" not in store:  # a fresh store (no file yet) never went through load_store's migration
        store["next_number"] = max(task_numbers(store["items"]).values(), default=0) + 1
    it["number"] = store["next_number"]
    store["next_number"] += 1


def task_numbers(items: list[dict]) -> dict[str, int]:
    """id -> stored short number, done items included (they keep theirs); merged items and
    items without one are left out."""
    return {it["id"]: it["number"] for it in items
            if isinstance(it, dict) and not it.get("merged_into") and isinstance(it.get("number"), int)}


def ref_label(number: int) -> str:
    return f"{REF_PREFIX}-{number}"


def resolve_ref(items: list[dict], ref) -> dict | None:
    """The item a caller means by `ref`: its wi_ id (done items included), or a short
    number as "CM-4", "cm4", "4" or 4 (done items too). Anything else is None, so a Jira
    key like "DS-4" is never read as a number."""
    if isinstance(ref, bool) or not isinstance(ref, (str, int)):
        return None
    text = str(ref).strip()
    found = next((it for it in items if isinstance(it, dict) and it.get("id") == text
                  and not it.get("merged_into")), None)
    if found is not None:
        return found
    match = _REF_RE.fullmatch(text)
    if not match:
        return None
    wanted = int(match.group(1))
    by_id = task_numbers(items)
    return next((it for it in items if by_id.get(it.get("id")) == wanted), None)


def clean_description(value) -> str | None:
    """Normalize an item's free-text description: line endings folded to \n, trimmed,
    capped at DESCRIPTION_MAX. Blank or non-text is None (no description)."""
    if not isinstance(value, str):
        return None
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    return text[:DESCRIPTION_MAX] or None


@_serialized
def new_item(source: str, title: str, external_key: str | None = None,
             external_url: str | None = None, status: str | None = None,
             duedate: str | None = None, duedate_has_time: bool = False,
             person: str | None = None, ts: float | None = None,
             description: str | None = None, created_by: dict | None = None,
             jira_key: str | None = None, project: str | None = None) -> dict:
    """Create a work item. For source=jira, seeds jira_last_seen so the first
    refresh never reports a false status/duedate change.

    `description` is free text shown under the title. `created_by` records who made
    the item when it was not the user's own click (a Claude tab: terminal/task_tools.py).
    `jira_key` is the Jira issue a manual item is the work, or a step, of (clean_jira_key).
    `project` is the project it belongs to (clean_project)."""
    jira_key = clean_jira_key(jira_key)
    project = clean_project(project)
    if ts is None:
        ts = time.time()
    store = load_store()
    if external_key:
        existing = next((
            it for it in store["items"]
            if not it.get("merged_into")
            and it.get("source") == source
            and it.get("external_key") == external_key
        ), None)
        if existing is not None:
            return existing
    max_order = max((it.get("sort_order", 0) for it in store["items"]), default=0.0)
    item = {
        "id": "wi_" + uuid.uuid4().hex[:8],
        "source": source,
        "external_key": external_key,
        "external_url": external_url,
        "title": title,
        "description": clean_description(description),
        "status": status,
        "duedate": duedate,
        "duedate_has_time": duedate_has_time,
        "person": person,
        "sort_order": max_order + _SORT_STEP,
        "done": False,
        "workflow_state": "active",
        "waiting_since": None,
        "created_at": ts,
        "closed_at": None,
        "jira_key": jira_key,
        "project": project,
        "jira_last_seen": (
            {"status": status, "duedate": duedate, "ts": ts} if source == "jira" else None
        ),
    }
    if created_by:
        item["created_by"] = created_by
    _take_number(store, item)
    store["items"].append(item)
    save_store(store)
    detail = {"source": source, "key": external_key}
    if created_by:
        detail["by"] = created_by.get("kind")
    log_action("create", wi=item["id"], detail=detail)
    return item


@_serialized
def new_item_once(source: str, title: str, **fields) -> tuple[dict, bool]:
    """new_item, unless an open item of the same source already carries this title.

    For a caller that may repeat itself (a model retrying a tool call): the second call
    gets the first item back instead of a twin. Returns (item, created). The check and
    the create share the store lock, so two racing calls still make one item."""
    wanted = (title or "").strip().casefold()
    for it in load_store()["items"]:
        if (not it.get("done") and not it.get("merged_into") and it.get("source") == source
                and (it.get("title") or "").strip().casefold() == wanted):
            return it, False
    return new_item(source, title, **fields), True


@_serialized
def rename_item(wi_id: str, title: str, ts: float | None = None) -> dict | None:
    """Rename a work item's title. Returns the updated item (or None if not found)."""
    if ts is None:
        ts = time.time()
    store = load_store()
    it = _find(store, wi_id)
    if not it:
        return None
    old = it.get("title")
    title = (title or "").strip()
    if not title or title == old:
        return it
    it["title"] = title
    save_store(store)
    log_action("rename", wi=wi_id, detail={"from": old, "to": title})
    return it


@_serialized
def set_description(wi_id: str, description: str | None) -> dict | None:
    """Replace a work item's description (blank clears it). Returns the updated item,
    or None if not found."""
    store = load_store()
    it = _find(store, wi_id)
    if not it:
        return None
    text = clean_description(description)
    if text == it.get("description"):
        return it
    it["description"] = text
    save_store(store)
    log_action("describe", wi=wi_id, detail={"chars": len(text or "")})
    return it


def clean_jira_key(value) -> str | None:
    """A Jira key ("DS-491"), trimmed and upper-cased; blank is None. Anything else raises
    ValueError: a URL or a bare number is a mistake, not a key."""
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    if not JIRA_KEY_RE.fullmatch(text):
        raise ValueError(f"not a Jira key: {value!r}")
    return text


@_serialized
def set_jira_key(wi_id: str, key: str | None) -> dict | None:
    """Set or clear (blank) the Jira issue a work item is the work of. Returns the updated
    item, or None if not found."""
    text = clean_jira_key(key)
    store = load_store()
    it = _find(store, wi_id)
    if not it:
        return None
    if text == it.get("jira_key"):
        return it
    it["jira_key"] = text
    save_store(store)
    log_action("jira_key", wi=wi_id, detail={"key": text})
    return it


def clean_project(value) -> str | None:
    """A project name with its whitespace collapsed; blank is None (not linked yet). PROJECT_NONE
    ("-") is kept as is. Anything that is not text, or is longer than PROJECT_MAX, raises
    ValueError."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"project must be text, not {type(value).__name__}")
    text = " ".join(value.split())
    if len(text) > PROJECT_MAX:
        raise ValueError(f"project is longer than {PROJECT_MAX} characters")
    return text or None


@_serialized
def set_project(wi_id: str, project: str | None) -> dict | None:
    """Set the project of a work item (blank clears it back to "not linked yet"; PROJECT_NONE
    marks it as outside any project). Any source. Returns the updated item, or None if not found."""
    text = clean_project(project)
    store = load_store()
    it = _find(store, wi_id)
    if not it:
        return None
    if text == it.get("project"):
        return it
    it["project"] = text
    save_store(store)
    log_action("project", wi=wi_id, detail={"project": text})
    return it


@_serialized
def import_projects(mapping: dict, dry_run: bool = False, force: bool = False) -> dict:
    """One-time import of task -> project links, {"CM-33": "Onboarding", "CM-11": None, ...}
    (None means PROJECT_NONE). Matches the stored short number of OPEN items only, and never
    overwrites a project already set. Records itself in the store, so a second run changes
    nothing unless `force`. Returns {"already", "set", "kept", "missing", "invalid"}; with
    `dry_run` nothing is written."""
    store = load_store()
    report = {"already": False, "set": [], "kept": [], "missing": [], "invalid": []}
    if store.get("projects_imported") and not force:
        report["already"] = True
        return report
    by_number = {it["number"]: it for it in store["items"]
                 if _is_open(it) and isinstance(it.get("number"), int)}
    for ref, name in mapping.items():
        match = _REF_RE.fullmatch(str(ref).strip())
        item = by_number.get(int(match.group(1))) if match else None
        if item is None:
            report["missing"].append(ref)
            continue
        try:
            value = PROJECT_NONE if name is None else clean_project(name)
        except ValueError:
            value = None
        if value is None:
            report["invalid"].append(ref)
        elif item.get("project") is not None:
            report["kept"].append(ref)
        else:
            report["set"].append((ref, value))
            if not dry_run:
                item["project"] = value
                log_action("project", wi=item["id"], detail={"project": value, "by": "import"})
    if not dry_run:
        store["projects_imported"] = {"at": time.time(), "set": len(report["set"])}
        save_store(store)
    return report


@_serialized
def complete_item(wi_id: str, ts: float | None = None) -> None:
    if ts is None:
        ts = time.time()
    store = load_store()
    it = _find(store, wi_id)
    if not it:
        return
    it["done"] = True
    it["closed_at"] = ts
    # Concluído não está mais esperando ninguém: sem isso o item ficava done+waiting.
    it["workflow_state"] = "active"
    it["waiting_since"] = None
    save_store(store)
    log_action("complete", wi=wi_id)


@_serialized
def reopen_item(wi_id: str, ts: float | None = None) -> dict | None:
    """Return a completed or parked item to the active queue."""
    if ts is None:
        ts = time.time()
    store = load_store()
    it = _find(store, wi_id)
    if not it:
        return None
    it["done"] = False
    it["closed_at"] = None
    it["workflow_state"] = "active"
    it["waiting_since"] = None
    it.pop("woke_at", None)
    it.pop("woke_by", None)
    if not isinstance(it.get("number"), int):
        _take_number(store, it)
    save_store(store)
    log_action("reopen", wi=wi_id, ts=ts)
    return it


@_serialized
def set_waiting(wi_id: str, waiting: bool = True, ts: float | None = None) -> dict | None:
    """Park/unpark an item. Parked ("waiting") means: I answered, nothing is expected from me
    until the other side comes back. Its tabs stay alive and the sidebar renders them under the
    item's own section -- so this writes NOTHING onto session_links. It used to flip
    link["archived"] on every link (plus an archived_before_waiting memo to undo it), which is
    what made "arquivar" and "aguardar" behave like two half-working versions of one idea and
    forced the archived-insensitive joins in api/bridge.py."""
    if ts is None:
        ts = time.time()
    store = load_store()
    it = _find(store, wi_id)
    if not it or it.get("done"):
        return it
    was_waiting = it.get("workflow_state") == "waiting"
    it["workflow_state"] = "waiting" if waiting else "active"
    if not waiting:
        it["waiting_since"] = None
    elif not was_waiting or not it.get("waiting_since"):
        it["waiting_since"] = ts  # re-parking an already-parked item keeps the original clock
    it.pop("woke_at", None)
    it.pop("woke_by", None)
    save_store(store)
    if was_waiting != waiting:
        log_action("wait" if waiting else "resume", wi=wi_id, ts=ts)
    return it


@_serialized
def ack_wake(wi_id: str) -> None:
    """Clear the "they answered" badge once the user has looked at the item. Not a state
    change (the item is already active) -- just marks the notice as seen."""
    store = load_store()
    it = _find(store, wi_id)
    if not it or "woke_at" not in it:
        return
    it.pop("woke_at", None)
    it.pop("woke_by", None)
    save_store(store)


# ---------- wake on reply (Teams) ----------
def teams_chat_id(it: dict) -> str | None:
    """chat_id out of a teams external_key ("teams:{chat_id}:{msg_id}"). None for any other
    source, or for teams items created before message ids were persisted -- those simply
    can't be woken automatically."""
    key = it.get("external_key") or ""
    if it.get("source") != "teams" or not key.startswith("teams:"):
        return None
    parts = key.split(":")
    return parts[1] if len(parts) >= 3 and parts[1] else None


def _iso_ts(value) -> float | None:
    """Graph createdDateTime ('2026-09-17T12:34:56.789Z') -> epoch seconds. None if unusable."""
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value:
        return None
    txt = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(txt)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        # Graph normally sends 'Z', but a payload without an offset would otherwise be read
        # as LOCAL time -- three hours in the past here, which puts a real reply before
        # waiting_since and the item never wakes up. Graph timestamps are UTC, so say so.
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


@_serialized
def wake_on_reply(chats: list[dict], now: float | None = None) -> list[dict]:
    """Unpark waiting Teams items whose chat got a message from the OTHER side after the item
    was parked, and return the items that woke up.

    `chats` is teams_graph.list_recent()'s shape: {chat_id, messages: [{sender_name, text, ts}]}
    where `messages` already excludes my own (list_recent filters from_me) -- so my own
    follow-up never wakes my own item. Compared strictly against waiting_since, so the very
    message that created the item can't wake it. Pure over its argument and idempotent: an
    item that woke is active, hence no longer a candidate.

    Only teams items are wakeable. A Jira or manual item parked on "waiting" has no reply
    signal to listen to; those stay manual-unpark."""
    if now is None:
        now = time.time()
    by_chat = {c.get("chat_id"): c for c in (chats or []) if c.get("chat_id")}
    if not by_chat:
        return []
    store = load_store()
    woken = []
    for it in store["items"]:
        if it.get("done") or it.get("merged_into") or it.get("workflow_state") != "waiting":
            continue
        chat_id = teams_chat_id(it)
        chat = by_chat.get(chat_id) if chat_id else None
        if not chat:
            continue
        since = it.get("waiting_since") or 0
        reply = next((m for m in (chat.get("messages") or [])
                      if (_iso_ts(m.get("ts")) or 0) > since), None)
        if not reply:
            continue
        it["workflow_state"] = "active"
        it["waiting_since"] = None
        it["woke_at"] = now
        it["woke_by"] = reply.get("sender_name") or it.get("person") or ""
        woken.append(it)
        log_action("wake", wi=it["id"], ts=now,
                   detail={"by": it["woke_by"], "preview": (reply.get("text") or "")[:120]})
    if woken:
        save_store(store)
    return woken


@_serialized
def reorder(ordered_ids: list[str]) -> None:
    """Rewrite sort_order to match the given order. NOT logged (view preference, not a work fact)."""
    store = load_store()
    pos = {wi_id: i for i, wi_id in enumerate(ordered_ids)}
    for it in store["items"]:
        if it["id"] in pos:
            it["sort_order"] = (pos[it["id"]] + 1) * _SORT_STEP
    save_store(store)


@_serialized
def apply_jira_snapshot(wi_id: str, status: str | None, duedate: str | None,
                        ts: float | None = None) -> None:
    """Diff a freshly fetched Jira status/duedate against jira_last_seen; log status/duedate
    changes and update. Seeded last_seen (from new_item) means the first refresh is a no-op."""
    if ts is None:
        ts = time.time()
    store = load_store()
    it = _find(store, wi_id)
    if not it:
        return
    seen = it.get("jira_last_seen") or {}
    if seen.get("status") != status:
        log_action("status", wi=wi_id, detail={"from": seen.get("status"), "to": status})
    if seen.get("duedate") != duedate:
        log_action("duedate", wi=wi_id, detail={"from": seen.get("duedate"), "to": duedate})
    it["status"] = status
    it["duedate"] = duedate
    it["jira_last_seen"] = {"status": status, "duedate": duedate, "ts": ts}
    save_store(store)


# ---------- session <-> item link (durable; NOT in sessions.json) ----------
@_serialized
def link(claude_session_id: str, wi_id: str, group_name: str | None = None,
         path: str | None = None, name: str | None = None) -> None:
    if not claude_session_id or not wi_id:
        return
    store = load_store()
    entry = store["session_links"].get(claude_session_id, {})
    entry.update({"wi_id": wi_id, "ts": time.time()})
    # Directory hints let "nova aba nesta issue" reopen in the same folder, and let the
    # sidebar name a session without a live terminal. Only overwrite when provided.
    if group_name is not None:
        entry["group_name"] = group_name
    if path is not None:
        entry["path"] = path
    if name is not None:
        entry["name"] = name
    store["session_links"][claude_session_id] = entry
    save_store(store)
    log_action("link", wi=wi_id, session=claude_session_id)


@_serialized
def unlink(claude_session_id: str) -> None:
    store = load_store()
    entry = store["session_links"].pop(claude_session_id, None)
    if entry is None:
        return
    save_store(store)
    log_action("unlink", wi=entry.get("wi_id"), session=claude_session_id)


@_serialized
def migrate_link(old_sid: str, new_sid: str) -> None:
    """Re-key a session's link/archived entry when the claude session_id changes
    under the same tab (user ran /clear or /resume). No-op if there's nothing to
    move or the target already has an entry (don't clobber a real link)."""
    if not old_sid or not new_sid or old_sid == new_sid:
        return
    store = load_store()
    links = store["session_links"]
    entry = links.get(old_sid)
    if entry is None or new_sid in links:
        return
    links[new_sid] = entry
    del links[old_sid]
    save_store(store)
    log_action("migrate", wi=entry.get("wi_id"), session=new_sid, detail={"from": old_sid})


# ---------- work log (low volume, never expires) ----------
def log_action(kind: str, wi: str | None = None, session: str | None = None,
               detail: dict | None = None, ts: float | None = None) -> None:
    if ts is None:
        ts = time.time()
    rec = {"ts": ts, "kind": kind}
    if wi is not None:
        rec["wi"] = wi
    if session is not None:
        rec["session"] = session
    if detail is not None:
        rec["detail"] = detail
    try:
        with open_append(_work_log_path()) as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def read_work_log(since: float | None = None) -> list[dict]:
    """All work-log records (optionally since a ts), oldest first. Tolerates corrupt lines."""
    p = _work_log_path()
    out: list[dict] = []
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if since is not None and rec.get("ts", 0) < since:
                    continue
                out.append(rec)
    except (FileNotFoundError, OSError):
        return []
    return out


def _day_bounds(days_back: int) -> tuple[float, float, str]:
    """(start_ts, end_ts, label) for a local calendar day `days_back` days ago."""
    today = datetime.now().date()
    day = today - timedelta(days=days_back)
    start = datetime(day.year, day.month, day.day)
    end = start + timedelta(days=1)
    return start.timestamp(), end.timestamp(), day.strftime("%Y-%m-%d")


def daily_digest(days: int = 2) -> list[dict]:
    """Daily-standup recap: for each of the last `days` local days (today first), the work
    items touched, grouped by item. Reorder/archive are view noise; waiting, resuming, and
    reopening are real workflow transitions. Never raises."""
    store = load_store()
    by_id = {it["id"]: it for it in store.get("items", [])}
    KINDS = {"create", "link", "complete", "status", "duedate", "wait", "resume", "reopen"}
    log = read_work_log()
    out = []
    for d in range(days):
        start, end, label = _day_bounds(d)
        recs = [r for r in log if start <= r.get("ts", 0) < end and r.get("kind") in KINDS]
        items: dict[str, dict] = {}
        for r in recs:
            wi = r.get("wi")
            if not wi:
                continue
            it = by_id.get(wi)
            if it and it.get("merged_into"):
                wi = it["merged_into"]
                it = by_id.get(wi)
            slot = items.setdefault(wi, {
                "wi_id": wi,
                "title": (it or {}).get("title") or "(item removido)",
                "external_key": (it or {}).get("external_key"),
                "source": (it or {}).get("source"),
                "kinds": set(),
                "done": bool((it or {}).get("done")),
            })
            slot["kinds"].add(r.get("kind"))
        # serialize sets -> sorted lists
        for slot in items.values():
            slot["kinds"] = sorted(slot["kinds"])
        out.append({"day": label, "days_back": d, "items": list(items.values())})
    return out


def resolve_work_item_id(session_links: dict, session_key: str | None,
                         claude_session_id: str | None) -> str:
    """Resolve a session identity to its linked Work Item id, or "" if none.

    Shared join helper for the two consumers that stamp `work_item_id` onto a
    normalized Hermes event: `agent_gateway`'s `GET /v1/events` route and
    `hermes_events.HermesEventsPublisher`'s stamping path. Both must load
    session_links once per batch (`load_store()` -- a full JSON parse) and
    call this pure function once per event, not reload the store per event.

    `session_links` is keyed by whatever the frontend passed to
    link() -- claude_session_id for claude terminals,
    session_key for other providers (see app.js sessionLinkKeyOf) -- so a
    lookup must try both, session_key first (mirrors work_overview's existing
    join, same rationale). Never raises: a caller
    normalizing a batch of events must degrade to "" for one malformed entry
    rather than fail the whole batch.
    """
    if not isinstance(session_links, dict):
        return ""
    for key in (session_key, claude_session_id):
        if not key:
            continue
        entry = session_links.get(key)
        if isinstance(entry, dict):
            wi_id = entry.get("wi_id")
            if isinstance(wi_id, str) and wi_id:
                return wi_id
    return ""


# ---------- event log (metadata only; one file per session_key per day) ----------
def log_event(session_key: str, event_name: str, tool_name: str | None = None,
              ts: float | None = None, claude_session_id: str | None = None) -> None:
    """Append one hook event, keyed by the stable session_key (tab-lifetime manager
    identity), not the mutable provider claude_session_id — so the partition survives
    /clear or /resume with no migration. claude_session_id rides along as a field for
    consumers that need the current provider id. Metadata only — never tool input,
    never prompt text (privacy: Q7)."""
    if not session_key or not event_name:
        return
    if ts is None:
        ts = time.time()
    rec = {
        "ts": ts,
        "session_key": session_key,
        "event": event_name,
        "tool": tool_name,
        "claude_session_id": claude_session_id,
    }
    try:
        with open_append(_event_file(session_key, ts)) as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _normalize_event(rec: dict) -> dict:
    """Normalize one parsed event record to the current shape, tolerating records
    written before the session_key rekey ({ts, session, event, tool}, where "session"
    was the provider claude_session_id and session_key was unknown)."""
    if "session_key" in rec:
        rec.setdefault("claude_session_id", None)
        return rec
    return {
        "ts": rec.get("ts"),
        "session_key": None,
        "claude_session_id": rec.get("session"),
        "event": rec.get("event"),
        "tool": rec.get("tool"),
    }


def _partition_overlaps(path: str, since: float | None, until: float | None) -> bool:
    """Can `events-YYYY-MM-DD-<key>.jsonl` hold a record inside [since, until]?

    The day in the filename is the LOCAL day of every ts inside it (see _event_file),
    so the partition's own range is [local midnight of D, local midnight of D+1).
    Skipping non-overlapping files is what keeps a tailing caller cheap: without it
    the publisher re-parsed every retained partition on each poll (measured: 264 ms
    of CPU to return 1 record across 97 files / 5.5 MB, down to ~100 ms with this
    filter). Anything whose name does not parse is INCLUDED — a filter must never be
    the reason an event disappears.

    Deliberately NOT filtered by file mtime, which would cut the tail case to near
    zero: mtime only bounds the newest ts inside if no producer ever logs a ts in
    the future, and a clock adjustment (or a replayed/synthetic ts) would then drop
    events silently. Losing a wake-up is worse than parsing a file."""
    if since is None and until is None:
        return True
    span = _day_span(os.path.basename(path)[7:17])   # events-YYYY-MM-DD-<key>.jsonl
    if span is None:
        return True
    start, end = span
    if since is not None and end <= since:
        return False
    if until is not None and start > until:
        return False
    return True


@functools.lru_cache(maxsize=512)
def _day_span(label: str) -> tuple[float, float] | None:
    """[local midnight of YYYY-MM-DD, next local midnight) as timestamps; None if it does
    not parse. Retention is 60 days, so the days repeat across hundreds of partitions."""
    try:
        day = datetime.strptime(label, "%Y-%m-%d")
    except ValueError:
        return None
    return day.timestamp(), (day + timedelta(days=1)).timestamp()


def read_events(since: float | None = None, until: float | None = None) -> list[dict]:
    """Glob + merge event partitions, tolerating half-written lines (Windows append)
    and old-shape records from before the session_key rekey (see _normalize_event).

    Partitions whose day cannot contain a record in range are skipped without being
    opened (see _partition_overlaps). The partitions of today and yesterday, which a tailing
    caller reads over and over, are parsed once and then only from where they had ended."""
    out: list[dict] = []
    paths = _event_partitions()
    recent = _recent_days()
    for fp in paths:
        if not _partition_overlaps(fp, since, until):
            continue
        tailed = os.path.basename(fp)[7:17] in recent
        for rec in (_tail_partition(fp) if tailed else _parse_partition(fp)):
            t = rec.get("ts", 0)
            if since is not None and t < since:
                continue
            if until is not None and t > until:
                continue
            out.append(dict(rec) if tailed else rec)
    with _TAIL_LOCK:
        live = set(paths)
        for fp in [p for p in _TAIL if p not in live or os.path.basename(p)[7:17] not in recent]:
            del _TAIL[fp]
    out.sort(key=lambda r: r.get("ts", 0))
    return out


def _recent_days() -> set[str]:
    now = datetime.now()
    return {(now - timedelta(days=d)).strftime("%Y-%m-%d") for d in (-1, 0, 1)}


def recent_events_sig() -> tuple:
    """Changes when any event was logged today or yesterday: what a tailing caller can check
    instead of reading. Any append moves the size, so nothing is missed whatever its ts."""
    recent = _recent_days()
    return tuple(sorted((os.path.basename(fp), file_sig(fp)) for fp in _event_partitions()
                        if os.path.basename(fp)[7:17] in recent))


def _parse_lines(lines) -> list[dict]:
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:   # corrupt line (JSON or UTF-8): keep the good ones
            continue
        if not isinstance(rec, dict):
            continue  # skip a validly-parsed non-object line (e.g. a bare number)
        out.append(_normalize_event(rec))
    return out


def _parse_partition(fp: str) -> list[dict]:
    try:
        with open(fp, "rb") as f:
            return _parse_lines(f)
    except OSError:
        return []


_TAIL: dict[str, dict] = {}   # partition -> {"ino", "off" (end of the last whole line), "recs"}
_TAIL_LOCK = threading.Lock()


def _tail_partition(fp: str) -> list[dict]:
    """Every record of a partition, parsing only what was appended since the last call. An
    unterminated last line is offered (as before) but parsed again until its newline lands."""
    with _TAIL_LOCK:
        sig = file_sig(fp)
        if sig is None:
            _TAIL.pop(fp, None)
            return []
        ino, _, size = sig
        entry = _TAIL.get(fp)
        if entry is None or entry["ino"] != ino or size < entry["off"]:
            entry = _TAIL[fp] = {"ino": ino, "off": 0, "recs": []}
        if size == entry["off"]:
            return entry["recs"]
        try:
            with open(fp, "rb") as f:
                f.seek(entry["off"])
                data = f.read()
        except OSError:
            return entry["recs"]
        whole = data.rfind(b"\n") + 1
        if whole:
            entry["recs"].extend(_parse_lines(data[:whole].split(b"\n")))
            entry["off"] += whole
        rest = _parse_lines([data[whole:]])
        return entry["recs"] + rest if rest else entry["recs"]


def work_overview(days: int = 2) -> dict:
    """Daily's 80/20 overview: recent work plus current waiting items."""
    store = load_store()
    items = store.get("items", [])
    waiting_items = [
        it for it in items
        if not it.get("done") and it.get("workflow_state") == "waiting"
    ]
    last_by_wi = {
        it["id"]: max(it.get("created_at") or 0, it.get("waiting_since") or 0)
        for it in waiting_items
    }
    waiting_ids = set(last_by_wi)
    session_to_wi = {
        sid: link.get("wi_id")
        for sid, link in store.get("session_links", {}).items()
        if link.get("wi_id") in waiting_ids
    }
    for rec in read_work_log():
        wi_id = rec.get("wi") or session_to_wi.get(rec.get("session"))
        if wi_id in waiting_ids:
            last_by_wi[wi_id] = max(last_by_wi[wi_id], rec.get("ts") or 0)
    since = min((
        it.get("waiting_since") or it.get("created_at") or 0
        for it in waiting_items
    ), default=None)
    if since is not None:
        for rec in read_events(since=since):
            # session_links may be keyed by session_key (other providers) or by
            # claude_session_id (claude terminals keep their pre-existing key, see
            # app.js sessionLinkKeyOf) — try both normalized fields from the event.
            wi_id = (session_to_wi.get(rec.get("session_key"))
                     or session_to_wi.get(rec.get("claude_session_id")))
            if wi_id in waiting_ids:
                last_by_wi[wi_id] = max(last_by_wi[wi_id], rec.get("ts") or 0)
    waiting = [{
        "wi_id": it["id"],
        "title": it.get("title") or "",
        "external_key": it.get("external_key"),
        "source": it.get("source"),
        "person": it.get("person"),
        "waiting_since": it.get("waiting_since"),
        "last_activity": last_by_wi.get(it["id"], 0),
    } for it in sorted(waiting_items, key=lambda x: x.get("sort_order") or 0)]
    digest = daily_digest(days)
    completed_today = sum(
        1 for it in (digest[0]["items"] if digest else [])
        if "complete" in it.get("kinds", [])
    )
    active_count = sum(
        1 for it in items
        if not it.get("done") and it.get("workflow_state") != "waiting"
    )
    return {
        "days": digest,
        "waiting": waiting,
        "counts": {
            "active": active_count,
            "waiting": len(waiting),
            "completed_today": completed_today,
        },
    }


@_serialized
def gc_events(max_age_days: int = 60) -> None:
    """Delete event partitions whose day-in-name is older than max_age_days (local time)."""
    cutoff = (datetime.now() - timedelta(days=max_age_days)).date()
    for fp in _event_partitions():
        span = _day_span(os.path.basename(fp)[7:17])
        if span is None:
            continue
        if datetime.fromtimestamp(span[0]).date() < cutoff:
            try:
                os.remove(fp)
            except OSError:
                pass
