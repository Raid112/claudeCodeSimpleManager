"""terminal/recent_closed.py: record, dedupe, 24h pruning, forget. Run: python tests/recent_closed_check.py"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cm-recent-")

from terminal import recent_closed as rc  # noqa: E402

NOW = 1_800_000_000.0
tab = {"group_name": "clones", "path": "C:/x", "terminal_type": "claude",
       "claude_session_id": "s1", "agent_session_id": "s1", "session_key": "k1",
       "custom_name": "aba", "wi_id": "wi_1", "junk": "dropped"}

r1 = rc.record(tab, now=NOW)
assert r1 and r1["closed_at"] == NOW and r1["id"] and "junk" not in r1, r1
assert [t["id"] for t in rc.list_tabs(now=NOW)] == [r1["id"]]

# same session closed again: one record, the newer one
r2 = rc.record(dict(tab, custom_name="aba 2"), now=NOW + 10)
listed = rc.list_tabs(now=NOW + 10)
assert [t["id"] for t in listed] == [r2["id"]] and listed[0]["custom_name"] == "aba 2", listed

# another session: newest first
r3 = rc.record(dict(tab, claude_session_id="s2", agent_session_id="s2", session_key="k2"), now=NOW + 20)
assert [t["id"] for t in rc.list_tabs(now=NOW + 20)] == [r3["id"], r2["id"]]

# nothing to revive
assert rc.record(dict(tab, terminal_type="powershell"), now=NOW) is None
assert rc.record(dict(tab, path=""), now=NOW) is None
assert rc.record("nope") is None

# 24h pruning rewrites the file
later = NOW + 10 + rc.KEEP_S + 1
assert [t["id"] for t in rc.list_tabs(now=later)] == [r3["id"]]
assert [t["id"] for t in rc._load()] == [r3["id"]], "pruned on read"

# forget
assert rc.forget(r3["id"]) is True
assert rc.forget(r3["id"]) is False
assert rc.forget("") is False
assert rc.list_tabs(now=later) == []

# corrupt file degrades to empty
rc._path().write_text("{not json", encoding="utf-8")
assert rc.list_tabs(now=NOW) == []

print("recent_closed: ok")
