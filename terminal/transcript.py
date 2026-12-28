"""
The end of a Claude Code transcript, without reading the rest.

A restored SDK tab repaints its last messages. claude_agent_sdk.get_session_messages answers
that by parsing the whole JSONL (up to 100 MB on this machine, 2 s of one core per tab, all
tabs at once at startup) to return a list whose tail is used. The conversation is a chain of
parentUuid links that ends in the file's last main-loop message, and a message is always
written after its parent, so walking it backwards from the end only ever needs the end.

tail_messages() returns exactly get_session_messages(...)[-limit:]; tests/transcript_check.py
holds the two against each other.
"""

import json
import os
import re
from pathlib import Path

FIRST_BLOCK = 512 * 1024
_ENTRY_TYPES = {"user", "assistant", "progress", "system", "attachment"}
_SESSION_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def projects_dir() -> str:
    root = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    return os.path.join(root, "projects")


def find_transcript(session_id: str, cwd: str | None = None) -> str | None:
    """Path of the session's JSONL: the project folder of `cwd` when it is there (one stat),
    any project folder otherwise (a session resumed from another directory)."""
    if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
        return None
    root, name = projects_dir(), session_id + ".jsonl"
    if cwd:
        try:
            folder = re.sub(r"[^a-zA-Z0-9]", "-", str(Path(cwd).resolve()))
        except OSError:
            folder = ""
        path = os.path.join(root, folder, name)
        if folder and os.path.isfile(path):
            return path
    try:
        with os.scandir(root) as folders:
            for folder in folders:
                path = os.path.join(folder.path, name)
                if os.path.isfile(path):
                    return path
    except OSError:
        pass
    return None


def tail_messages(path: str, limit: int) -> list[dict]:
    """The last `limit` user/assistant entries of the main conversation, oldest first, as the
    raw transcript entries ("type", "message", ...).

    Only the lines on the chain are parsed as JSON. The rest (tool progress, snapshots, side
    chains, often most of the file) is passed over by searching for the next parent's
    `"uuid":"..."`, which parentUuid fields and quoted text cannot match."""
    with open(path, "rb") as f:
        lines = _Backwards(f)
        leaf = _leaf(lines)
        if leaf is None:   # nothing but side chains (or nothing): the rare, small case
            f.seek(0)
            return _whole_chain(_entries(f.read()), limit)
        out, seen, cur = [], set(), leaf
        while cur is not None and cur["uuid"] not in seen:
            seen.add(cur["uuid"])
            if _visible(cur):
                out.append(cur)
                if len(out) == limit:
                    break
            cur = lines.entry(cur["parentUuid"]) if cur.get("parentUuid") else None
    out.reverse()
    return out


def _visible(entry: dict) -> bool:
    return entry.get("type") in ("user", "assistant") and not (
        entry.get("isMeta") or entry.get("isSidechain") or entry.get("teamName"))


def _entry(line: bytes) -> dict | None:
    if b'"uuid"' not in line:
        return None
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    ok = isinstance(entry, dict) and entry.get("type") in _ENTRY_TYPES and isinstance(entry.get("uuid"), str)
    return entry if ok else None


class _Backwards:
    """Lines of a file from the end to the start, read in blocks that double."""

    def __init__(self, f):
        self._f = f
        self._start = f.seek(0, os.SEEK_END)   # file offset where _buf begins
        self._buf = b""
        self._end = 0                          # _buf[:_end] is what is left to look at
        self._block = FIRST_BLOCK

    def _more(self, keep: int) -> bool:
        """Prepend the block before _buf, of which only the first `keep` bytes still matter."""
        if self._start == 0:
            return False
        start = max(0, self._start - self._block)
        self._f.seek(start)
        self._buf = self._f.read(self._start - start) + self._buf[:keep]
        self._end = len(self._buf)
        self._start = start
        self._block *= 2
        return True

    def previous(self) -> bytes | None:
        """The line before the last one returned."""
        while True:
            end = self._end
            if end and self._buf[end - 1] == 10:
                end -= 1
            cut = self._buf.rfind(b"\n", 0, end)
            if cut >= 0 or self._start == 0:
                if self._end == 0:
                    return None
                self._end = cut + 1
                return self._buf[cut + 1:end]
            self._more(self._end)

    def entry(self, uuid: str) -> dict | None:
        """The nearest entry with that uuid before the last line returned; None (and the file
        used up) when there is none."""
        needle = b'"uuid":"' + uuid.encode() + b'"'
        while True:
            at = self._buf.rfind(needle, 0, self._end)
            if at < 0:
                # Only a line cut by the block's start could still hold it.
                if not self._more((self._buf.find(b"\n", 0, self._end) + 1) or self._end):
                    return None
                continue
            begin = self._buf.rfind(b"\n", 0, at) + 1
            if begin == 0 and self._start:
                self._more(self._end)
                continue
            end = self._buf.find(b"\n", at, self._end)
            line = self._buf[begin:end if end >= 0 else self._end]
            self._end = begin
            found = _entry(line)
            if found is not None and found["uuid"] == uuid:
                return found


def _leaf(lines: _Backwards) -> dict | None:
    """The message the main conversation ends in: from each entry nobody answers, back to the
    nearest message. Children come after their parents, so going backwards every answer to an
    entry has been seen by the time the entry is, and the first main leaf met is the last one
    in the file."""
    answered, walking = set(), set()
    while True:
        line = lines.previous()
        if line is None:
            return None
        entry = _entry(line)
        if entry is None:
            continue
        uid, parent = entry["uuid"], entry.get("parentUuid")
        if uid not in answered or uid in walking:
            walking.discard(uid)
            if entry.get("type") not in ("user", "assistant"):
                if parent:
                    walking.add(parent)
            elif _visible(entry):
                return entry
        if parent:
            answered.add(parent)


def _entries(data: bytes) -> list[dict]:
    return [e for e in map(_entry, data.split(b"\n")) if e is not None]


def _whole_chain(entries: list[dict], limit: int) -> list[dict]:
    """The same answer from every entry of the file, when no main leaf exists."""
    by_uuid = {e["uuid"]: e for e in entries}
    index = {e["uuid"]: i for i, e in enumerate(entries)}
    parents = {e["parentUuid"] for e in entries if e.get("parentUuid")}
    leaf = None
    for entry in entries:
        seen, cur = set(), None if entry["uuid"] in parents else entry
        while cur is not None and cur["uuid"] not in seen:
            seen.add(cur["uuid"])
            if cur.get("type") in ("user", "assistant"):
                leaf = max(index[cur["uuid"]], -1 if leaf is None else leaf)
                break
            cur = by_uuid.get(cur.get("parentUuid"))
    out, seen, cur = [], set(), None if leaf is None else entries[leaf]
    while cur is not None and cur["uuid"] not in seen:
        seen.add(cur["uuid"])
        if _visible(cur):
            out.append(cur)
        cur = by_uuid.get(cur.get("parentUuid"))
    return out[:limit][::-1]
