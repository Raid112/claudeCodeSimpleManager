"""Checks for suspended tabs (terminal/pty_manager.py): a parked task's tab drops its
process when idle and resumes with --resume. Fake winpty.PTY (no real process), fake
tree CPU, %LOCALAPPDATA% redirected to a temp dir.

Run: python tests/suspend_check.py
"""

import base64
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_passed = 0
_failed = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ok   {name}")
    else:
        _failed += 1
        print(f"  FAIL {name}  {extra}")


SPAWNS: list["FakePTY"] = []


class FakePTY:
    pid = None  # _kill_tree no-ops on a falsy pid

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.alive = True
        self.writes: list[str] = []
        SPAWNS.append(self)

    def spawn(self, appname, cmdline=None, cwd=None, env=None):
        self.cmdline = cmdline
        return True

    def isalive(self):
        return self.alive

    def read(self):
        return ""

    def write(self, data):
        self.writes.append(data)
        return True

    def set_size(self, cols, rows):
        self.cols, self.rows = cols, rows


class _FakeWinptyModule:
    PTY = FakePTY


def _decode_ps(cmdline: str) -> str:
    return base64.b64decode(cmdline.split("-EncodedCommand ")[1]).decode("utf-16le")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="suspend_check_"))
    os.environ["LOCALAPPDATA"] = str(tmp)

    import terminal.pty_manager as pm
    from terminal.pty_manager import PtyManager, PtySession
    from terminal.hook_state import write_event, read_state
    from terminal import work_items, hermes_events

    original_winpty = pm.winpty
    pm.winpty = _FakeWinptyModule
    cpu = {"value": 0.0}
    original_cpu = PtySession.cpu_snapshot

    # One long-lived process (pid 1) carrying cpu["value"], plus cpu["extra"] processes.
    def fake_snapshot(self):
        if self.pty is None:
            return None
        snap = {(1, 1.0): cpu["value"]}
        snap.update(cpu.get("extra", {}))
        return snap

    PtySession.cpu_snapshot = fake_snapshot
    try:
        mgr = PtyManager()
        sid = "11111111-2222-3333-4444-555555555555"

        # 1. restore as suspended: no process, registered, alive, reported suspended
        before = len(SPAWNS)
        s = mgr.create_session("g", str(tmp), terminal_type="claude",
                               claude_session_id=sid, suspended=True)
        check("suspended restore spawns nothing", len(SPAWNS) == before)
        check("suspended tab is registered", mgr.find_by_session_key(s.session_key) is s)
        check("suspended tab reads as alive (ws stays open)", s.is_alive)
        row = next(r for r in mgr.get_all_sessions() if r["id"] == s.id)
        check("get_all_sessions reports suspended", row["suspended"] is True and row["is_alive"] is True)
        check("read/write/resize are safe without a process",
              s.read() == "" and s.write("x") is False and (s.resize(100, 40) or True))
        exits = [e for e in work_items.read_events()
                 if e.get("session_key") == s.session_key
                 and e.get("event") == hermes_events.PROCESS_EXITED_EVENT]
        check("no process_exited while suspended", exits == [])

        # 2. wake resumes the same conversation under the same tab id
        tab_id = s.id
        check("wake_session returns True", mgr.wake_session(s.id, 90, 33))
        check("wake spawned one process", len(SPAWNS) == before + 1)
        cmd = _decode_ps(SPAWNS[-1].cmdline)
        check("wake uses --resume <id>", f"--resume {sid}" in cmd, cmd)
        check("wake keeps the tab id", s.id == tab_id and mgr.get_session(tab_id) is s)
        check("woken tab is no longer suspended", s.suspended is False)
        check("wake uses the given size", (SPAWNS[-1].cols, SPAWNS[-1].rows) == (90, 33))
        check("second wake is a no-op", mgr.wake_session(s.id) is False)

        # 3. suspend gate: needs two samples >= window apart with low CPU
        t0 = 1000.0
        cpu["value"] = 10.0
        check("first sample -> measuring", mgr.suspend_session(s.id, now=t0) == "measuring")
        check("inside the window -> measuring (no new sample)",
              mgr.suspend_session(s.id, now=t0 + 30) == "measuring")
        cpu["value"] = 10.0 + 0.3 * 61  # 30% of a core: background work
        check("busy tree -> busy", mgr.suspend_session(s.id, now=t0 + 61) == "busy")
        check("busy tab keeps its process", s.suspended is False and s.pty is not None)
        cpu["value"] += 0.05 * 61        # 5% of a core: idle claude + MCPs
        check("idle tree -> suspended", mgr.suspend_session(s.id, now=t0 + 122) == "suspended")
        check("suspended tab has no process", s.suspended is True and s.pty is None)
        check("suspend again -> suspended (idempotent)", mgr.suspend_session(s.id) == "suspended")

        # 4. mid-turn / permission dialog is never suspended, whatever the CPU
        mgr.wake_session(s.id)
        write_event(sid, "UserPromptSubmit", tab_id=s.id, session_key=s.session_key)
        check("hook state running", (read_state(s.id) or {}).get("status") == "running")
        check("running tab -> busy", mgr.suspend_session(s.id, now=t0 + 500) == "busy")
        write_event(sid, "Stop", tab_id=s.id, session_key=s.session_key)

        # 5. a stale first sample is re-taken instead of trusted
        cpu["value"] = 50.0
        mgr.suspend_session(s.id, now=t0 + 1000)
        check("sample older than max age -> measuring again",
              mgr.suspend_session(s.id, now=t0 + 1000 + mgr.SUSPEND_SAMPLE_MAX_AGE_S + 1) == "measuring")

        # 6. CPU that cannot be measured counts as busy
        PtySession.cpu_snapshot = lambda self: None
        mgr._cpu_samples.clear()
        check("unmeasurable CPU -> busy", mgr.suspend_session(s.id, now=t0 + 5000) == "busy")
        PtySession.cpu_snapshot = fake_snapshot

        # 6b. a heavy child (test host) exiting inside the window must not look idle
        mgr._cpu_samples.clear()
        cpu["value"] = 100.0
        cpu["extra"] = {(2, 2.0): 300.0}          # testhost with 300 s of CPU
        check("sample with testhost -> measuring",
              mgr.suspend_session(s.id, now=t0 + 6000) == "measuring")
        cpu["extra"] = {}                          # testhost exited; survivor idle
        check("heavy child exited in window -> busy",
              mgr.suspend_session(s.id, now=t0 + 6061) == "busy")
        check("busy tab still has its process", s.suspended is False)
        # a light helper (git) that came and went does not block
        mgr._cpu_samples[s.id] = (t0 + 6200, {(1, 1.0): 100.0, (3, 3.0): 0.1})
        check("light helper gone -> suspended",
              mgr.suspend_session(s.id, now=t0 + 6261) == "suspended")
        mgr.wake_session(s.id)
        # a process spawned inside the window counts in full
        mgr._cpu_samples[s.id] = (t0 + 7000, {(1, 1.0): 100.0})
        cpu["extra"] = {(4, 4.0): 30.0}            # compiler started and burned 30 s
        check("new busy process -> busy", mgr.suspend_session(s.id, now=t0 + 7061) == "busy")
        cpu["extra"] = {}
        # prompt landing between the checks and the kill
        mgr._cpu_samples[s.id] = (t0 + 8000, {(1, 1.0): 100.0})
        def racing_lock(key, _orig=mgr.registry.lock_for):
            write_event(sid, "UserPromptSubmit", tab_id=s.id, session_key=s.session_key)
            return _orig(key)
        mgr.registry.lock_for = racing_lock
        check("prompt racing the kill -> busy", mgr.suspend_session(s.id, now=t0 + 8061) == "busy")
        del mgr.registry.lock_for
        check("raced tab keeps its process", s.suspended is False)
        write_event(sid, "Stop", tab_id=s.id, session_key=s.session_key)

        # 7. tabs that cannot resume as themselves are never suspended
        ps = mgr.create_session("g", str(tmp), terminal_type="powershell", suspended=True)
        check("powershell restore ignores suspended", ps.suspended is False and ps.pty is not None)
        check("powershell suspend -> unsupported", mgr.suspend_session(ps.id) == "unsupported")
        codex_new = mgr.create_session("g", str(tmp), terminal_type="codex", suspended=True)
        check("codex without a session id ignores suspended", codex_new.suspended is False)

        # 8. a prompt to a suspended tab wakes it first, then writes
        mgr.suspend_session(s.id)  # make sure: force suspend directly
        s.suspend()
        check("tab suspended before prompt", s.suspended)
        mgr.HOOKS_WAKE_GRACE_S = 0.0
        mgr.MOD_WAKE_SETTLE_S = 0.0
        ok = mgr.send_owned_prompt(s.session_key, "oi", submit=False)
        check("owned prompt to suspended tab is written", ok is True)
        check("prompt woke the tab", s.suspended is False)
        check("prompt landed on the new process", any("oi" in w for w in SPAWNS[-1].writes))

        # 9. restart of a suspended tab brings it back too
        s.suspend()
        mgr.restart_session(s.id, 80, 24)
        check("restart clears suspended", s.suspended is False and s.pty is not None)

        # 10. close of a suspended tab works and forgets it
        s.suspend()
        mgr.close_session(s.id)
        check("close removes a suspended tab", mgr.get_session(s.id) is None)
    finally:
        pm.winpty = original_winpty
        PtySession.cpu_seconds = original_cpu
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{_passed} passed, {_failed} failed")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
