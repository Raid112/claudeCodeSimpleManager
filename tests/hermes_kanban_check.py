"""KanbanEventsPublisher: coalescing, linked-only, card text, no-chat drop."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["LOCALAPPDATA"] = tempfile.mkdtemp()  # cursor file goes here, not the real one

from terminal import hermes_kanban, work_items  # noqa: E402


class Clock:
    def __init__(self):
        import time
        self.now = time.time() + 3600  # an hour past any cursor the parent seeded

    def __call__(self):
        return self.now


def make(chat="local-chat-1"):
    clock = Clock()
    wakes = []
    pub = hermes_kanban.KanbanEventsPublisher(
        coalesce_s=45, chat_finder=lambda: chat, clock=clock,
        waker=lambda c, t, b, s: (wakes.append((c, t, b, s)) or (True, "t_1")))
    return pub, clock, wakes


def ev(key, kind="task_completed", wi="wi_1", **extra):
    base = {"event_id": key + kind, "event_type": kind, "session_key": key, "work_item_id": wi,
            "status": "ready", "tool_name": "", "ts": "2026-11-25T12:00:00+00:00",
            "hermes_initiated": False}
    base.update(extra)
    return base


def fake_store():
    return {"items": [{"id": "wi_1", "title": "Isa tombamento"}, {"id": "wi_2", "title": "PR billing#1"}],
            "session_links": {"csid-a": {"wi_id": "wi_1", "group_name": "clones"}}}


work_items.load_store = fake_store


def test_stale_cursor_is_fast_forwarded():
    pub, clock, _ = make()
    assert pub._cursor["last_ts"] == clock.now


def test_unlinked_tab_is_skipped_and_linked_ones_coalesce():
    pub, clock, wakes = make()
    assert pub._publish_one(ev("tab-x", wi="")) == "skip_bad"
    assert pub._publish_one(ev("tab-a")) == "sent"
    clock.now += 10
    assert pub._publish_one(ev("tab-b", kind="permission_requested", wi="wi_2", tool_name="Bash")) == "sent"
    assert pub._publish_one(ev("tab-a", hermes_initiated=True)) == "sent"  # same tab: latest wins
    assert pub.flush_due() is False and wakes == []  # window still open
    clock.now += 40
    assert pub.flush_due() is True
    assert len(wakes) == 1
    chat, title, body, summary = wakes[0]
    assert chat == "local-chat-1" and title == "[abas] 2 aba(s) mudaram"
    assert "Isa tombamento [clones] aba tab-a: terminou o turno (resposta a prompt seu)" in body
    assert "PR billing#1 [?] aba tab-b: pediu permissão (Bash)" in body
    assert summary.startswith("Isa tombamento: terminou") or "Isa tombamento: terminou" in summary
    assert len(summary) <= hermes_kanban.SUMMARY_MAX
    assert pub.status()["counters"]["wakes"] == 1 and pub.status()["counters"]["unlinked_skipped"] == 1
    assert pub.flush_due(force=True) is False  # nothing pending


def test_no_live_chat_drops_with_a_note():
    pub, clock, wakes = make(chat=None)
    pub._publish_one(ev("tab-a"))
    assert pub.flush_due(force=True) is False and wakes == []
    assert "no live Hermes chat" in pub.status()["last_error"]


def test_kanban_wake_runs_create_subscribe_complete():
    calls = []

    class R:
        def __init__(self, out="", rc=0):
            self.stdout, self.stderr, self.returncode = out, "", rc

    def runner(exe, *args):
        calls.append(args)
        return R("Created t_abc123 (ready)") if args[0] == "create" else R()

    ok, detail = hermes_kanban.kanban_wake(Path("H"), "chat-9", "T", "B", "S", runner=runner)
    assert ok and detail == "t_abc123"
    assert calls[0] == ("create", "T", "--body", "B")
    assert calls[1] == ("notify-subscribe", "t_abc123", "--platform", "local", "--chat-id", "chat-9",
                        "--chat-type", "dm", "--delivery-mode", "wake")
    assert calls[2] == ("complete", "t_abc123", "--summary", "S")


def test_hermes_initiated_by_order_not_age():
    pub, clock, wakes = make()
    pub._journal_cache_ok = True
    pub._journal_last_write_ts = {"tab-a": 1000.0}
    from datetime import datetime, timezone
    iso = lambda t: datetime.fromtimestamp(t, tz=timezone.utc).isoformat()
    first = ev("tab-a", ts=iso(1000.0 + 1800))  # a 30-min /pr-review run
    pub._stamp_guard_fields(first)
    assert first["hermes_initiated"] is True
    second = ev("tab-a", ts=iso(1000.0 + 2400))  # Caio talking to it afterwards
    pub._stamp_guard_fields(second)
    assert second["hermes_initiated"] is False


def test_failed_subscribe_is_not_a_wake():
    class R:
        def __init__(self, out="", rc=0):
            self.stdout, self.stderr, self.returncode = out, "", rc

    def runner(exe, *args):
        if args[0] == "create":
            return R("Created t_x1 (ready)")
        return R(rc=1) if args[0] == "notify-subscribe" else R()

    ok, detail = hermes_kanban.kanban_wake(Path("H"), "c", "T", "B", "S", runner=runner)
    assert not ok and "notify-subscribe" in detail


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
    print(f"{len(tests)} hermes kanban checks passed")
