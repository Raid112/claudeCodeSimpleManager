"""
Manages pywinpty pseudo-terminal instances for Claude Code sessions.

Each claude session is spawned with a session id we own (`--session-id <uuid>`)
and per-session hooks (`--settings <generated file>`). Those hooks report the
session's authoritative state (running/ready/tooluse/waiting) via terminal/hook_state.py,
which `get_all_sessions` reads back. There is no longer any need to poll the
~/.claude/projects directory to discover the session id.
"""

import os
import re
import subprocess
import threading
import time
import uuid
import winpty
from pathlib import Path

from terminal.input_debug import log_input_boundary
from terminal.hook_state import delete_state, read_state, write_event
from terminal.mod_bridge import TabModState
from terminal.agent_contracts import (
    ACTION_SEND_PROMPT, EXECUTION_SENT, EXECUTION_UNKNOWN, STATUS_APPROVED, STATUS_EXPIRED,
)
from terminal import agent_decisions, conpty, ui_log
from terminal.input_protocol import prepare_composer_message, InputProtocolError
from terminal.session_registry import SessionRegistry
from terminal.session_support import (
    build_resume_command,
    build_powershell_command,
    find_codex_session_id,
    find_opencode_session_id,
    list_opencode_session_ids,
)


# Events the mod may report (mods/claudemanager-bridge translates native engine
# events into this hook vocabulary; see plan section 4). Anything else is refused.
MOD_EVENTS = frozenset({
    "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "StopFailure",
    "PermissionAsk", "SessionEnd",
})

# The mod's PermissionAsk only says tool.check answered `ask` and the call was still
# held a few seconds later. Under `auto` the classifier routinely holds it 5-30s with
# no dialog, so the ask counts only if the tab actually drew a permission dialog.
# Bash/Edit/MCP ("Do you want to ..."), AskUserQuestion and ExitPlanMode all end in
# "Esc to cancel". claude 2.1.304 separates the words with cursor-column jumps
# (ESC[nG), not spaces, so those become spaces before matching.
_DIALOG_RE = re.compile(r"Do you want to|Would you like to proceed|Esc to cancel|❯\s*1\.\s*Yes")
_CURSOR_COL_RE = re.compile(r"\x1b\[\d*[GC]")
_ANSI_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b.")
OUTPUT_TAIL = 16384
# Output kept for a tab whose websocket is away (page reloading, reconnecting). Past this the
# reader stops and the child blocks on its pipe, which is what happened from the first byte
# when only the websocket read the PTY.
OUTPUT_BUFFER_MAX = 8 * 1024 * 1024
# A program that just started is read as it writes, wherever its tab is: it may be asking the
# terminal what it can do.
STARTUP_LIVE_S = 20.0
# A program whose reader rests (set_pace) must never fill the pipe, or it would wait for us.
# Rests start short and double only while less than a quarter of the pipe piles up in one.
ROOM_BYTES = conpty.PIPE_BYTES // 4
FIRST_REST_S = 0.25   # after a quiet spell
FLOW_REST_S = 0.02    # it is printing faster than that
# config.json "pty_backend": "winpty" goes back to pywinpty's own reader (main.py).
USE_CONPTY = True
_winpty = winpty   # tests put a fake in `winpty`


def _new_pty(cols: int, rows: int):
    if USE_CONPTY and winpty is _winpty:
        try:
            return conpty.PTY(cols, rows)
        except Exception as exc:
            ui_log.log("pty.conpty.failed", src="py", error=f"{type(exc).__name__}: {exc}"[:200])
    return winpty.PTY(cols, rows)


def shows_permission_dialog(output: str) -> bool:
    return bool(_DIALOG_RE.search(_ANSI_RE.sub("", _CURSOR_COL_RE.sub(" ", output))))


def build_child_env(base: dict, tab_id: str, session_key: str, extra: dict | None = None) -> str:
    """Build the null-separated environment block pywinpty's `spawn(env=...)` expects.

    pywinpty's `env` replaces the *whole* child environment (it is not overlaid on
    the parent's), so callers must seed `base` from `dict(os.environ)` to keep
    everything the child normally inherits (PATH, SystemRoot, ...). Only the two
    tab-identity vars (plus `extra`, the mod bridge's URL and token) are added on top. Windows also carries pseudo-variables whose
    NAME starts with `=` (e.g. `=C:`, `=ExitCode` — per-drive cwd tracking); these
    are not valid `name=value` pairs for CreateProcessW's env block and are dropped.
    Format per winpty.PTY.spawn's docstring: each `name=value` pair separated by a
    single `\0`, plus a trailing `\0`.
    """
    merged = dict(base)
    merged["CLAUDEMANAGER_TAB"] = tab_id
    merged["CLAUDEMANAGER_SESSION_KEY"] = session_key
    merged.update(extra or {})
    entries = [f"{k}={v}" for k, v in merged.items() if not k.startswith("=")]
    return "\0".join(entries) + "\0"


def _codex_sessions_root() -> Path:
    return Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex")) / "sessions"


def _opencode_database_path() -> Path:
    data_root = os.environ.get("XDG_DATA_HOME")
    if data_root:
        return Path(data_root) / "opencode" / "opencode.db"
    return Path.home() / ".local" / "share" / "opencode" / "opencode.db"


def _kill_tree(pty) -> None:
    """Force-kill the PTY's powershell and everything under it (claude, node, MCP
    servers). Writing "exit" like PtySession.kill() does would just be typed into claude."""
    try:
        pid = pty.pid
    except Exception:
        return
    if not pid:
        return
    try:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                       capture_output=True, timeout=10,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        pass


class PtySession:
    """A single PTY session running a terminal command."""

    def __init__(
        self,
        session_id: str,
        group_name: str,
        path: str,
        cols: int,
        rows: int,
        terminal_type: str = "claude",
        continue_session: bool = False,
        claude_session_id: str = None,
        agent_session_id: str = None,
        session_key: str = None,
        resume: bool = False,
        hooks_settings_path: str = None,
        mod_bridge=None,
        mod_dir: str = None,
        hello_timeout_s: float = 30.0,
        suspended: bool = False,
    ):
        self.id = session_id
        self.group_name = group_name
        self.path = path
        self.terminal_type = terminal_type
        self.claude_session_id = claude_session_id
        self.agent_session_id = agent_session_id or claude_session_id
        self.session_key = session_key or str(uuid.uuid4())
        self.hooks_settings_path = hooks_settings_path
        # "mod": the claudemanager-bridge mod reports state over mod_bridge and the
        # --settings hooks are left out (both would double every event, plan D6).
        # "hooks": the --hook-notify path. Per tab, so a tab whose mod never says
        # hello can be restarted in hooks mode (plan D7).
        self.mod_bridge = mod_bridge
        self.mod_dir = mod_dir
        self.hello_timeout_s = hello_timeout_s
        self.mode = "mod" if (mod_bridge and mod_dir and terminal_type == "claude") else "hooks"
        self.mod: TabModState | None = None
        # True only while restart() swaps the PTY: the ws reader checks is_alive when it is
        # woken, and the old process dying mid-swap must not close the tab's websocket.
        self._respawning = False
        # Output by event: from the first add_output_listener on, a thread blocks in the PTY
        # read (no wakeups while the child is quiet) and read() drains what it collected.
        self._out_cond = threading.Condition()
        self._out_chunks: list[str] = []
        self._out_pending = 0
        self._listeners: list = []
        self._evented = False
        self._closed = False
        self._pace = 0.0                  # set_pace
        self._hurry = threading.Event()   # a shorter pace came while the reader was waiting
        self._live_until = 0.0            # STARTUP_LIVE_S after the last spawn
        self._nap = FIRST_REST_S          # the reader's last rest
        self._reader: threading.Thread | None = None
        self.on_change = None   # called when the process ends (PtyManager: push to the UI)
        # Suspended = registered tab (same id, session_key, websocket) with no process
        # underneath: a parked ("aguardando") task's tab costs ~2 GB of commit per
        # claude + MCP tree for nothing. wake() resumes it with --resume.
        self._cols, self._rows = cols, rows
        self.suspended = bool(suspended) and self.resumable
        if self.suspended:
            self._out_tail, self._out_total, self._tool_marks = "", 0, {}
            self.pty = None
        else:
            self.pty = self._spawn(cols, rows, continue_session, resume)

    # ---------- output by event ----------
    def add_output_listener(self, listener) -> None:
        """`listener()` runs on the reader thread when there is something to read() after the
        last read() left nothing, and when the process ends. It must only hand over."""
        with self._out_cond:
            self._listeners.append(listener)
            self._evented = True
        self._start_reader()

    def remove_output_listener(self, listener) -> None:
        with self._out_cond:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def set_pace(self, every: float) -> None:
        """Read what the program prints at most every `every` seconds; 0 = as it comes. In
        between it waits in the pipe (terminal/conpty.py) and then arrives as one piece, so a tab
        nobody is looking at costs one wakeup per beat instead of one per frame it draws."""
        faster, self._pace = every < self._pace, every
        if faster:
            self._hurry.set()

    def _signal(self) -> None:
        with self._out_cond:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener()
            except Exception:
                pass   # a websocket that just went away

    def _start_reader(self) -> None:
        pty = self.pty
        with self._out_cond:
            if not self._evented or pty is None or self._closed:
                return
            current = self._reader
            if current is not None and current.is_alive() and getattr(current, "pty", None) is pty:
                return
            thread = threading.Thread(target=self._read_loop, args=(pty,),
                                      name=f"pty-{self.id}", daemon=True)
            thread.pty, thread.retired = pty, False
            self._reader = thread
            thread.start()   # inside: is_alive() above must not see it unstarted

    def _retire_reader(self) -> None:
        """The process was replaced or put away. Its reader holds the PTY while it blocks, and
        something that outlived the process tree (a server started detached) keeps the console
        open: without this it would go on, printing into the tab's next process. The reader's
        exit drops the last reference, which closes the console."""
        reader = self._reader
        if reader is None or reader is threading.current_thread():
            return
        reader.retired = True
        with self._out_cond:
            self._out_cond.notify_all()
        # Repeated because a cancel between two reads cancels nothing.
        for _ in range(100):
            pty = getattr(reader, "pty", None)
            if pty is None or not reader.is_alive():
                break
            self._hurry.set()   # waiting for its beat
            try:
                pty.cancel_io()
            except Exception:
                break
            pty = None
            reader.join(0.02)
        self._hurry.clear()

    def _read_loop(self, pty) -> None:
        empty = drained = 0
        me = threading.current_thread()
        while not self._closed and not me.retired:
            asked = time.monotonic()
            try:
                data = pty.read(True)   # blocks with the GIL released
            except Exception:
                break                   # the process ended, or kill() cancelled the read
            if me.retired:
                break
            if data:
                empty = 0
                self._take_output(pty, data)
                drained += len(data)
                if len(data) < conpty.READ_BYTES // 2:   # that was all there was
                    self._rest(drained, quiet=time.monotonic() - asked > FIRST_REST_S)
                    drained = 0
            else:                       # half a character; anything else must not spin
                empty += 1
                time.sleep(min(0.05, 0.001 * empty))
        me.pty = None
        if self._closed:
            # kill(): dropping the last reference closes the pseudo console, which ends
            # whatever still runs in it. Here, so a slow close never holds the event loop.
            self.pty = None
            return
        # The pipe can break a moment before the process counts as dead.
        deadline = time.monotonic() + 2.0
        while self.pty is pty and not self._respawning and time.monotonic() < deadline:
            try:
                if not pty.isalive():
                    break
            except Exception:
                break
            time.sleep(0.02)
        if self.pty is pty and not self._respawning:
            self._signal()
            if self.on_change is not None:
                self.on_change()

    def _rest(self, drained: int, quiet: bool) -> None:
        """Between two reads, at the tab's pace. Every tab rests until the same beat: one
        wakeup of the websocket loop and of the page for all of them."""
        pace, now = self._pace, time.monotonic()
        if not pace or now < self._live_until:
            return
        nap = FLOW_REST_S if drained > ROOM_BYTES else FIRST_REST_S if quiet else 2 * self._nap
        self._nap = min(nap, pace)
        if self._hurry.wait(min(self._nap, pace - now % pace)):
            self._hurry.clear()

    def _take_output(self, pty, data: str) -> None:
        with self._out_cond:
            first = not self._out_chunks
            self._out_chunks.append(data)
            self._out_pending += len(data)
            self._note_output(data)
        if first:
            self._signal()
        with self._out_cond:
            while (self._out_pending > OUTPUT_BUFFER_MAX and self.pty is pty and not self._closed
                   and not threading.current_thread().retired):
                self._out_cond.wait(1.0)

    def _note_output(self, data: str) -> None:
        self._out_total += len(data)
        self._out_tail = (self._out_tail + data)[-OUTPUT_TAIL:]

    @property
    def resume_id(self) -> str | None:
        return self.claude_session_id if self.terminal_type == "claude" else self.agent_session_id

    @property
    def resumable(self) -> bool:
        """Only a conversational tab with a known provider session can come back as
        itself after its process is gone; anything else would wake as a new chat."""
        return self.terminal_type in {"claude", "codex", "opencode"} and bool(self.resume_id)

    def _spawn(self, cols: int, rows: int, continue_session: bool, resume: bool):
        # What the process printed lately, and how much it printed before each open
        # tool call (by tool_use_id), so a PermissionAsk is checked against the
        # output of its own call only, never a dialog an earlier call drew.
        self._out_tail = ""
        self._out_total = 0
        self._tool_marks: dict[str, int] = {}
        pty = _new_pty(cols, rows)
        self._live_until = time.monotonic() + STARTUP_LIVE_S
        extra_env = None
        if self.mode == "mod":
            # A fresh token per process: issuing revokes the previous one, so a
            # restarted tab's old process can no longer report.
            token = self.mod_bridge.tokens.issue(self.id)
            extra_env = {"CLAUDEMANAGER_BRIDGE_URL": self.mod_bridge.url,
                         "CLAUDEMANAGER_BRIDGE_TOKEN": token}
            self.mod = TabModState(self.hello_timeout_s)
        else:
            self.mod = None
        cmdline = build_resume_command(
            self.terminal_type,
            session_id=(self.claude_session_id if self.terminal_type == "claude" else self.agent_session_id),
            continue_session=continue_session,
            hooks_path=None if self.mode == "mod" else self.hooks_settings_path,
            resume_session=resume,
            plugin_dir=self.mod_dir if self.mode == "mod" else None,
        )

        # Tag the child env with this tab's id (and the stable session_key) so the
        # Claude Code hooks (grandchildren of powershell) can report WHICH tab they
        # belong to, independent of the session_id they carry — which the user can
        # swap via /clear or /resume. Passed explicitly per spawn rather than
        # mutated on os.environ: create_session runs on whichever thread calls it
        # (the pywebview bridge thread for UI-initiated sessions, the
        # ThreadingHTTPServer handler thread for agent_gateway-initiated ones), so
        # two concurrent creations mutating the same global os.environ would race
        # and cross-assign tab ids between sessions.
        env_block = build_child_env(os.environ, self.id, self.session_key, extra_env)
        powershell_cmdline = build_powershell_command(cmdline)
        pty.spawn(
            r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            cmdline=powershell_cmdline,
            cwd=self.path,
            env=env_block,
        )
        return pty

    def restart(self, cols: int, rows: int, mode: str | None = None):
        """Kill the provider process and start it again under the SAME tab id and
        session_key, resuming the current conversation. For a CLI that got slow or
        stuck: the tab, its websocket and its work-item link all survive; only the
        process underneath is new. Kill before spawn so two claudes never write the
        same session transcript at once. `mode="hooks"` drops the mod for this tab
        (the "mod off" fallback); `mode="mod"` only applies to a claude tab with a
        bridge."""
        if mode == "hooks" or (mode == "mod" and self.mod_bridge and self.mod_dir
                               and self.terminal_type == "claude"):
            self.mode = mode
        self._respawning = True
        try:
            _kill_tree(self.pty)
            self._retire_reader()
            delete_state(self.id)  # the new process is idle until its first hook
            resume_id = self.claude_session_id if self.terminal_type == "claude" else self.agent_session_id
            self.pty = self._spawn(
                cols, rows,
                continue_session=(self.terminal_type == "claude" and not resume_id),
                resume=bool(resume_id),
            )
            self.suspended = False
            self._cols, self._rows = cols, rows
            ui_log.log("pty.restart", src="py", session=self.id, cols=cols, rows=rows,
                       resumed=bool(resume_id))
        finally:
            self._respawning = False
            self._start_reader()

    def suspend(self) -> bool:
        """Kill the process tree and keep the tab. is_alive stays True while suspended,
        so the websocket reader idles instead of closing and get_all_sessions does not
        report a process_exited. Late mod events from the dying process are dropped
        (on_* ignore a tab with no mod state) and its token is revoked."""
        if self.suspended or not self.resumable:
            return False
        self.suspended = True
        pty, self.pty = self.pty, None
        _kill_tree(pty)
        self._retire_reader()
        self.mod = None
        if self.mod_bridge is not None:
            try:
                self.mod_bridge.tokens.revoke(self.id)
            except Exception:
                pass
        delete_state(self.id)
        self._tool_marks = {}
        ui_log.log("pty.suspend", src="py", session=self.id)
        return True

    def wake(self, cols: int | None = None, rows: int | None = None) -> bool:
        """Start the process again with --resume under the same tab id. The tab's
        websocket (if attached) picks the new PTY up on its next read."""
        if not self.suspended:
            return False
        cols, rows = cols or self._cols, rows or self._rows
        self._respawning = True
        try:
            self.pty = self._spawn(cols, rows, continue_session=False, resume=True)
            self.suspended = False
            self._cols, self._rows = cols, rows
            ui_log.log("pty.wake", src="py", session=self.id, cols=cols, rows=rows)
        finally:
            self._respawning = False
            self._start_reader()
        return True

    def cpu_snapshot(self) -> dict | None:
        """User+system CPU per process of the whole tree (powershell, claude, MCP
        servers, background shells, test hosts), keyed by (pid, create_time) so a
        recycled pid is a new process. None when it cannot be measured: callers treat
        that as busy. Per process, not a tree total: a busy child that exits between
        two samples would take its whole CPU history out of a total and make a build
        look idle."""
        if self.pty is None:
            return None
        try:
            import psutil
            root = psutil.Process(self.pty.pid)
            snap = {}
            for proc in [root] + root.children(recursive=True):
                try:
                    t = proc.cpu_times()
                    snap[(proc.pid, proc.create_time())] = t.user + t.system
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            return snap
        except Exception:
            return None

    @staticmethod
    def cpu_used_between(prev: dict, cur: dict) -> float:
        """CPU spent between two snapshots by the processes alive at `cur`: survivors
        count their delta, newcomers their full time (a compiler/test host spawned in
        the window). Processes that exited in the window count nothing, which is why
        callers also refuse when a big share of the earlier tree is gone."""
        used = 0.0
        for key, cpu in cur.items():
            used += max(cpu - prev.get(key, 0.0), 0.0)
        return used

    @property
    def is_alive(self) -> bool:
        if self._respawning or self.suspended:
            return True
        try:
            return self.pty.isalive()
        except Exception:
            return False

    def read(self) -> str:
        """Everything printed since the last call, "" when there is nothing. Never blocks."""
        if self._evented:
            with self._out_cond:
                if not self._out_chunks:
                    return ""
                data = "".join(self._out_chunks)
                self._out_chunks.clear()
                self._out_pending = 0
                self._out_cond.notify_all()
            return data
        if self.pty is None:
            return ""
        try:
            data = self.pty.read()
        except Exception:
            return ""
        if data:
            self._note_output(data)
        return data

    def track_tool(self, event: str, tool_use_id: str | None) -> None:
        if event == "PreToolUse" and tool_use_id:
            self._tool_marks[tool_use_id] = self._out_total
        elif event == "PostToolUse" and tool_use_id:
            self._tool_marks.pop(tool_use_id, None)
        elif event in ("Stop", "StopFailure", "SessionEnd"):
            self._tool_marks.clear()

    def permission_dialog_shown(self, tool_use_id: str | None) -> bool:
        if self._pace:   # off screen: what it drew may still be in the pipe
            self._hurry.set()
            time.sleep(0.05)
        tail = self._out_tail
        mark = self._tool_marks.get(tool_use_id) if tool_use_id else None
        if mark is None:
            return shows_permission_dialog(tail[-4096:])
        since = self._out_total - mark
        return since > 0 and shows_permission_dialog(tail[-since:])

    def write(self, data: str):
        if self.pty is None:
            return False
        try:
            log_input_boundary("pty-write", data, session_id=self.id)
            self.pty.write(data)
            return True
        except Exception:
            return False

    def resize(self, cols: int, rows: int):
        """Tell the PTY its new size. A FAILURE HERE IS INVISIBLE to the user: xterm already
        reflowed to `cols`x`rows`, the child process keeps the old size, and the screen stays
        broken until some later resize happens to succeed (switching tabs, minimizing) --
        the exact symptom being chased. Still best-effort, but no longer silent: both
        outcomes land in the UI log next to the frontend's own resize records."""
        self._cols, self._rows = cols, rows
        if self.pty is None:
            return
        try:
            self.pty.set_size(cols, rows)
            ui_log.log("pty.resize", src="py", session=self.id, cols=cols, rows=rows)
        except Exception as exc:
            ui_log.log("pty.resize.failed", src="py", session=self.id, cols=cols, rows=rows,
                       error=f"{type(exc).__name__}: {exc}")

    def kill(self):
        pty, reader = self.pty, self._reader
        self._closed = True
        self._hurry.set()   # a reader waiting for its beat
        with self._out_cond:
            self._out_cond.notify_all()
        if pty is None:
            return
        try:
            pty.write("exit\r\n")
        except Exception:
            pass
        # The reader holds the PTY while it blocks: without this the closed tab's process
        # would live on. Repeated because a cancel between two reads cancels nothing.
        for _ in range(50):
            if reader is None or not reader.is_alive():
                break
            try:
                pty.cancel_io()
            except Exception:
                break
            reader.join(0.02)


class PtyManager:
    """Manages all PTY sessions."""

    def __init__(self, hooks_settings_path: str = None, mod_bridge=None, mod_dir: str = None,
                 hello_timeout_s: float = 30.0, sdk_options: dict | None = None):
        self.sessions: dict[str, PtySession] = {}
        # Instância --sdk: abas claude viram terminal/sdk_session.SdkSession (None = PTY).
        self.sdk_options = sdk_options
        self.hooks_settings_path = hooks_settings_path
        self.mod_bridge = mod_bridge
        self.mod_dir = mod_dir
        self.hello_timeout_s = hello_timeout_s
        if mod_bridge is not None:
            mod_bridge.sink = self
        self.registry = SessionRegistry()
        # Called when what get_all_sessions() answers may have changed for a reason no file
        # records (tab opened/closed/suspended, process exit, mod hello and usage). The hook
        # state files are watched on disk (terminal/push.py).
        self.on_change = None
        # process_exited producer (Hermes plan Task 4): report-once set + its
        # own lock, guarding get_all_sessions() against double-emitting when
        # the pywebview poll thread and an agent_gateway handler thread call
        # it concurrently for the same dead session.
        self._exit_reported: set[str] = set()
        self._exit_report_lock = threading.Lock()
        # suspend_session's idle check: tab id -> (monotonic ts, per-process CPU snapshot).
        self._cpu_samples: dict[str, tuple[float, dict]] = {}

    def create_session(
        self,
        group_name: str,
        path: str,
        cols: int = 120,
        rows: int = 30,
        terminal_type: str = "claude",
        continue_session: bool = False,
        claude_session_id: str = None,
        agent_session_id: str = None,
        session_key: str = None,
        suspended: bool = False,
    ) -> PtySession:
        """``suspended=True`` registers the tab without starting a process (a parked
        task's tab at startup). Ignored for a tab that could not resume as itself."""
        session_id = str(uuid.uuid4())[:8]

        # Decide how to launch claude and what session id it will own.
        resume = False
        if terminal_type == "claude":
            if claude_session_id:
                resume = True  # restoring a known session
                # No stale-state cleanup needed: state is keyed by tab id (a fresh
                # uuid per spawn), so the new tab starts with no state file — idle
                # until the first hook fires.
            elif not continue_session:
                claude_session_id = str(uuid.uuid4())  # fresh session, we own the id

        if self.sdk_options is not None and terminal_type == "claude":
            from terminal.sdk_session import SdkSession
            session = SdkSession(session_id, group_name, path, claude_session_id=claude_session_id,
                                 session_key=session_key, resume=resume, options=self.sdk_options,
                                 mod_bridge=self.mod_bridge)
            return self._add_session(session)

        codex_root = _codex_sessions_root()
        codex_before = set(codex_root.rglob("*.jsonl")) if terminal_type == "codex" and codex_root.exists() else set()
        opencode_db = _opencode_database_path()
        opencode_before = list_opencode_session_ids(opencode_db) if terminal_type == "opencode" else set()
        started_at_ms = int(time.time() * 1000)

        session = PtySession(
            session_id,
            group_name,
            path,
            cols,
            rows,
            terminal_type=terminal_type,
            continue_session=continue_session,
            claude_session_id=claude_session_id,
            agent_session_id=agent_session_id,
            session_key=session_key,
            resume=resume,
            hooks_settings_path=self.hooks_settings_path,
            mod_bridge=self.mod_bridge,
            mod_dir=self.mod_dir,
            hello_timeout_s=self.hello_timeout_s,
            suspended=suspended,
        )
        self._add_session(session)
        if terminal_type in {"codex", "opencode"} and not agent_session_id and not session.suspended:
            thread = threading.Thread(
                target=self._discover_agent_session,
                args=(session, codex_root, codex_before, opencode_db, opencode_before, started_at_ms),
                daemon=True,
            )
            thread.start()
        return session

    def _add_session(self, session):
        session.on_change = self._changed
        self.sessions[session.id] = session
        self.registry.register(session)
        self._changed()
        return session

    def _changed(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:
                pass

    def _discover_agent_session(
        self,
        session: PtySession,
        codex_root: Path,
        codex_before: set[Path],
        opencode_db: Path,
        opencode_before: set[str],
        started_at_ms: int,
    ):
        for _ in range(60):
            if session.agent_session_id:
                return
            if session.terminal_type == "codex":
                found = find_codex_session_id(codex_root, codex_before)
            else:
                found = find_opencode_session_id(opencode_db, session.path, started_at_ms, opencode_before)
            if found:
                session.agent_session_id = found
                try:
                    self.registry.refresh_aliases(session)
                except ValueError:
                    pass
                self._changed()
                return
            if not session.is_alive:
                return
            time.sleep(0.5)

    def get_session(self, session_id: str) -> PtySession | None:
        return self.sessions.get(session_id)

    def restart_session(self, session_id: str, cols: int, rows: int, mode: str | None = None) -> bool:
        session = self.sessions.get(session_id)
        if session is None:
            return False
        with self.registry.lock_for(session.session_key):
            session.restart(cols, rows, mode=mode)
        self._cpu_samples.pop(session_id, None)
        self._changed()
        return True

    # ---------- suspend / wake (parked tasks' tabs) ----------
    # Idle = the whole process tree used under SUSPEND_IDLE_CPU_RATIO of one core,
    # averaged over at least SUSPEND_IDLE_WINDOW_S. Measured 2026-12-07: idle tabs
    # (claude + ~15 MCPs) sit at 3-6% of a core, a tab running tests in the
    # background at 2000%, a tab mid-turn at 60-100%.
    SUSPEND_IDLE_WINDOW_S = 60.0
    SUSPEND_IDLE_CPU_RATIO = 0.15
    SUSPEND_SAMPLE_MAX_AGE_S = 600.0
    SUSPEND_HEAVY_EXIT_CPU_S = 5.0
    # Hooks-mode tabs send no hello: give the resumed TUI this long before writing.
    HOOKS_WAKE_GRACE_S = 8.0
    MOD_WAKE_SETTLE_S = 1.0

    def suspend_session(self, session_id: str, now: float | None = None) -> str:
        """Suspend a tab only if it is idle. Returns:
        ``suspended`` (now or already), ``unsupported`` (cannot resume as itself),
        ``busy`` (mid-turn, permission dialog, or the tree is using CPU: background
        tests/builds), ``measuring`` (needs a second CPU sample at least
        SUSPEND_IDLE_WINDOW_S after the first; cheap to call every few seconds),
        ``not_found``."""
        session = self.sessions.get(session_id)
        if session is None:
            return "not_found"
        if session.suspended:
            return "suspended"
        if not session.resumable:
            return "unsupported"
        st = read_state(session.id)
        if st and st.get("status") in ("running", "tooluse"):
            self._cpu_samples.pop(session_id, None)
            return "busy"
        now = time.monotonic() if now is None else now
        prev = self._cpu_samples.get(session_id)
        if prev is not None and now - prev[0] < self.SUSPEND_IDLE_WINDOW_S:
            return "measuring"
        snap = session.cpu_snapshot()
        if not snap:
            self._cpu_samples.pop(session_id, None)
            return "busy"
        if prev is None or now - prev[0] > self.SUSPEND_SAMPLE_MAX_AGE_S:
            self._cpu_samples[session_id] = (now, snap)
            return "measuring"
        prev_snap = prev[1]
        ratio = PtySession.cpu_used_between(prev_snap, snap) / max(now - prev[0], 1e-6)
        # Processes that exited inside the window took their CPU with them. If a
        # heavy one left (a build or test run finishing), measure again instead of
        # trusting a quiet-looking remainder. Short-lived helpers (git, shells) that
        # come and go while idle carry almost no CPU and do not count.
        heavy_gone = [k for k, cpu in prev_snap.items()
                      if k not in snap and cpu >= self.SUSPEND_HEAVY_EXIT_CPU_S]
        if ratio >= self.SUSPEND_IDLE_CPU_RATIO or heavy_gone:
            self._cpu_samples[session_id] = (now, snap)
            return "busy"
        self._cpu_samples.pop(session_id, None)
        with self.registry.lock_for(session.session_key):
            # A prompt may have landed between the checks above and here.
            st = read_state(session.id)
            if st and st.get("status") in ("running", "tooluse"):
                return "busy"
            session.suspend()
        self._changed()
        return "suspended"

    def wake_session(self, session_id: str, cols: int | None = None, rows: int | None = None) -> bool:
        session = self.sessions.get(session_id)
        if session is None:
            return False
        with self.registry.lock_for(session.session_key):
            woke = session.wake(cols, rows)
        self._cpu_samples.pop(session_id, None)
        self._changed()
        return woke

    def _ensure_awake(self, session: "PtySession") -> None:
        """A programmatic prompt to a suspended tab: wake it and wait until the TUI
        can take input. A prompt written before the mod's hello can be lost
        (agent_gateway). Nothing is read here: the tab's websocket drains the PTY."""
        if not getattr(session, "suspended", False):
            return
        self.wake_session(session.id)
        if session.mode == "mod":
            deadline = time.monotonic() + session.hello_timeout_s
            while time.monotonic() < deadline:
                mod = session.mod
                if mod is not None and mod.hello:
                    break
                time.sleep(0.25)
            time.sleep(self.MOD_WAKE_SETTLE_S)
        else:
            time.sleep(self.HOOKS_WAKE_GRACE_S)

    # ---------- mod bridge sink (terminal/mod_bridge.py) ----------
    def on_hello(self, tab_id: str, body: dict) -> None:
        session = self.sessions.get(tab_id)
        if session is None or session.mod is None:
            return
        session.mod.hello = {
            "plugin_version": str(body.get("plugin_version") or "")[:40],
            "engine_version": str(body.get("engine_version") or "")[:40],
            "ts": time.time(),
        }
        self._changed()

    def on_event(self, tab_id: str, body: dict) -> None:
        session = self.sessions.get(tab_id)
        if session is None or session.mod is None:
            return
        event = body.get("event")
        session_id = body.get("session_id")
        if event not in MOD_EVENTS or not isinstance(session_id, str) or not session_id:
            raise ValueError("bad event")
        tool = body.get("tool_name")
        tool_use_id = body.get("tool_use_id") if isinstance(body.get("tool_use_id"), str) else None
        session.track_tool(event, tool_use_id)
        if event == "PermissionAsk" and not session.permission_dialog_shown(tool_use_id):
            # The mode (auto classifier) is still deciding; nobody is being asked.
            # Not logged either: the event log feeds Hermes' permission_requested.
            ui_log.log("mod.ask.unconfirmed", src="py", session=session.id,
                       tool=tool if isinstance(tool, str) else None)
            return
        write_event(
            session_id, event,
            tool_name=tool if isinstance(tool, str) else None,
            tab_id=session.id, session_key=session.session_key,
            flags={"aborted": body.get("aborted") is True, "error": body.get("error") is True},
            apply_state=session.mod.accept_seq(body.get("seq")),
        )

    def on_usage(self, tab_id: str, body: dict) -> None:
        session = self.sessions.get(tab_id)
        if session is None or session.mod is None:
            return
        context = body.get("context") if isinstance(body.get("context"), dict) else {}
        limits = body.get("rateLimits") if isinstance(body.get("rateLimits"), list) else []
        cost = body.get("cost") if isinstance(body.get("cost"), dict) else {}
        session.mod.usage = {
            "context": {k: context.get(k) for k in ("tokens", "window", "percent")},
            "rate_limits": [{k: lim.get(k) for k in ("kind", "percentUsed", "resetsAt")}
                            for lim in limits[:4] if isinstance(lim, dict)],
            "cost_usd": cost.get("usd"),
            "ts": time.time(),
        }
        self._changed()

    def close_session(self, session_id: str):
        session = self.sessions.get(session_id)
        if not session or not self.registry.begin_close(session.session_key):
            return
        try:
            self.sessions.pop(session_id, None)
            self._cpu_samples.pop(session_id, None)
            delete_state(session.id)  # state is keyed by tab id
            if self.mod_bridge is not None:
                self.mod_bridge.tokens.revoke(session.id)
            session.kill()
        finally:
            self.registry.finish_close(session.session_key)
            with self._exit_report_lock:
                # session_key is a fresh uuid4 per spawn (never reused), so this
                # is just hygiene against an unbounded set over the app's lifetime,
                # not a correctness requirement.
                self._exit_reported.discard(session.session_key)
            self._changed()

    def _maybe_report_exit(self, session: "PtySession", alive: bool) -> None:
        """Emit exactly one ``process_exited`` event for an UNEXPECTED PTY
        alive->dead transition (Hermes plan Task 4). Called from
        ``get_all_sessions``, which is polled every 2s from the pywebview UI
        thread AND called from the agent_gateway's ThreadingHTTPServer handler
        threads -- so this must never raise, and two concurrent callers seeing
        the same dead session must still only produce one event.

        An intentional close (``close_session`` / ``close_all``, both routed
        through ``registry.begin_close``) removes the session from
        ``self.sessions`` before the PTY is ever touched, so the closing
        thread itself never observes its own session here. The remaining race
        is a concurrent ``get_all_sessions`` call that snapshotted
        ``self.sessions`` (see the ``list(...)`` in that method) just before
        the removal, then evaluates ``is_alive`` after the close already
        began -- ``registry.is_closing`` closes exactly that window.
        """
        if alive:
            return
        key = session.session_key
        try:
            with self._exit_report_lock:
                if key in self._exit_reported or self.registry.is_closing(key):
                    return
                self._exit_reported.add(key)
            from terminal import work_items
            from terminal.hermes_events import PROCESS_EXITED_EVENT
            work_items.log_event(key, PROCESS_EXITED_EVENT, claude_session_id=session.claude_session_id)
        except Exception:
            pass

    def find_by_session_key(self, session_key: str) -> PtySession | None:
        return self.registry.find_by_session_key(session_key)

    def send_prompt(self, session_key: str, text: str, request_id: str,
                    decision_id: str, proposal_hash: str) -> dict:
        """Write one approved semantic prompt and return a host-only receipt.

        A successful receipt means the host accepted the PTY write. It does not claim
        that a provider consumed or completed the prompt.
        """
        session = self.find_by_session_key(session_key)
        if session is None:
            raise KeyError(session_key)
        if session.terminal_type == "powershell":
            raise PermissionError("PowerShell is not a conversational provider")
        try:
            prepared = prepare_composer_message(
                text, bracketed_paste_mode=True, provider=session.terminal_type)
        except InputProtocolError:
            raise
        self._ensure_awake(session)
        with self.registry.lock_for(session_key):
            decision = agent_decisions.get_decision(decision_id)
            if decision is None:
                raise PermissionError("prompt requires an approved proposal")
            if decision["proposal_hash"] != proposal_hash:
                raise ValueError("proposal hash does not match")
            if decision["status"] == STATUS_EXPIRED:
                raise ValueError("proposal_expired")
            action = decision["proposal"].get("action") or {}
            target = action.get("target") or {}
            parameters = action.get("parameters") or {}
            if action.get("type") != ACTION_SEND_PROMPT:
                raise ValueError("proposal action type does not match send_prompt")
            if target.get("session_key") != session_key:
                raise ValueError("proposal target does not match session_key")
            if parameters.get("text") != text:
                raise ValueError("prompt does not match approved proposal")
            existing = decision.get("execution") or {}
            if existing.get("request_id") == request_id:
                if existing.get("state") in {EXECUTION_SENT, EXECUTION_UNKNOWN}:
                    return existing
                if existing.get("state") == "ACCEPTED":
                    result = agent_decisions.append_execution_result(decision_id, {
                        "request_id": request_id,
                        "state": EXECUTION_UNKNOWN,
                        "reason": "host restarted after accepted write without receipt",
                    })
                    return result.get("execution") or result
            if decision["status"] != STATUS_APPROVED:
                raise PermissionError("prompt requires an approved proposal")
            accepted = agent_decisions.execute_approved(decision_id, proposal_hash, request_id)
            try:
                written = bool(session.write(prepared))
            except Exception:
                written = False
            if not written:
                result = agent_decisions.append_execution_result(decision_id, {
                    "request_id": request_id,
                    "state": EXECUTION_UNKNOWN,
                    "reason": "PTY write outcome is unknown",
                    "provider_processed": False,
                })
                return result.get("execution") or result
            result = agent_decisions.append_execution_result(decision_id, {
                "request_id": request_id,
                "state": EXECUTION_SENT,
                "result": "host_write_accepted",
                "provider_processed": False,
            })
            return result.get("execution") or accepted

    def send_owned_prompt(self, session_key: str, text: str, submit: bool = True) -> bool:
        """Write one prompt into a Hermes-owned tab with no approval decision.

        Ownership, group allow-list and idempotency are the gateway's job; this
        only refuses non-conversational tabs and serializes with other writes to
        the same session. Returns whether the host accepted the PTY write.

        ``submit=False`` leaves the trailing Enter out: the caller sends it as a
        separate write. The Claude TUI reads text+\\r in one chunk as a paste, and
        for a long prompt starting with "/" it strips the \\r as an "invisible
        character" and waits for a manual Enter (measured 2026-11-26).
        """
        session = self.find_by_session_key(session_key)
        if session is None:
            raise KeyError(session_key)
        if session.terminal_type == "powershell":
            raise PermissionError("PowerShell is not a conversational provider")
        prepared = prepare_composer_message(
            text, bracketed_paste_mode=True, provider=session.terminal_type)
        if not submit and prepared.endswith("\r"):
            prepared = prepared[:-1]
        self._ensure_awake(session)
        with self.registry.lock_for(session_key):
            try:
                return bool(session.write(prepared))
            except Exception:
                return False

    def get_all_sessions(self) -> list[dict]:
        result = []
        for s in list(self.sessions.values()):
            # State is keyed by the tab id (s.id); the hook writes the CURRENT claude
            # session_id as a field. If it differs from what we launched with, the user
            # swapped sessions inside the tab (/clear or /resume) — follow it so restore
            # and links target the live session, not the stale original.
            st = read_state(s.id)
            cur = st.get("session_id") if st else None
            if cur and cur != s.claude_session_id:
                try:
                    from terminal import work_items
                    # Aba claude vinculada antes de ter session_id foi gravada pela
                    # session_key (app.js sessionLinkKeyOf); sem isso o vínculo se perdia.
                    old = s.claude_session_id or (
                        s.session_key if s.terminal_type == "claude" else None)
                    work_items.migrate_link(old, cur)
                except Exception:
                    pass
                s.claude_session_id = cur
            alive = s.is_alive
            self._maybe_report_exit(s, alive)
            result.append(
                {
                    "id": s.id,
                    "group_name": s.group_name,
                    "path": s.path,
                    "is_alive": alive,
                    "suspended": bool(getattr(s, "suspended", False)),
                    "claude_session_id": s.claude_session_id,
                    "agent_session_id": s.agent_session_id,
                    "session_key": s.session_key,
                    "terminal_type": s.terminal_type,
                    "state": st.get("status") if st else None,
                    "state_ts": st.get("ts") if st else None,
                    "state_flags": {k: True for k in ("aborted", "error") if st and st.get(k)},
                    "mod_state": s.mod.state() if s.mod is not None else None,
                    "usage": s.mod.usage if s.mod is not None else getattr(s, "usage", None),
                    "sdk": getattr(s, "mode", "") == "sdk",
                }
            )
        return result

    def close_all(self):
        for session in list(self.sessions.values()):
            self.close_session(session.id)
        self.sessions.clear()
