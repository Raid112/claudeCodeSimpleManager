"""
CPU priority for what the user is looking at.

This app lives next to a dozen agents running builds and tests, so 100% CPU is its normal
weather. At normal priority a keystroke then queues behind compiler threads at every hop
(this process, the console host, the CLI, the browser processes). Measured 2026-12-22 with all
12 threads busy, key to echo through ConPTY: median 27 to 107 ms at normal priority, 0.65 ms
with every hop one class above (ABOVE_NORMAL). None of them is a CPU hog, so the builds lose
next to nothing.

Raised: this process, its WebView2 processes, the console hosts of its tabs, and the CLI of the
tab on screen, only while it is on screen. Children of the CLI (MCP servers, builds, tests)
stay at normal: Windows does not inherit ABOVE_NORMAL. config.json "priority_boost": false
turns it off.
"""

import ctypes
import os
import threading
import time
from ctypes import wintypes

NORMAL, ABOVE_NORMAL = 0x20, 0x8000
_HOSTS = {"openconsole.exe", "conhost.exe"}
_WEBVIEW = "msedgewebview2.exe"
# The CLI starts a moment after its shell: look again this long after the tab came on screen.
_RETRY_S = (1.5, 4.0)

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.GetPriorityClass.argtypes = [wintypes.HANDLE]
_k32.GetPriorityClass.restype = wintypes.DWORD
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.GetCurrentProcess.restype = wintypes.HANDLE


class _Entry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


_k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
_k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]


def children_by_parent() -> dict[int, list[tuple[int, str]]]:
    """parent pid -> [(pid, lowercase exe name)] for every process."""
    out: dict[int, list] = {}
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)
    if snap is None or snap == wintypes.HANDLE(-1).value:
        return out
    try:
        entry = _Entry(dwSize=ctypes.sizeof(_Entry))
        more = _k32.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            out.setdefault(entry.th32ParentProcessID, []).append(
                (entry.th32ProcessID, entry.szExeFile.lower()))
            more = _k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _k32.CloseHandle(snap)
    return out


def set_class(pid: int, wanted: int, only_from: int | None = None) -> bool:
    """Put a process in a priority class. `only_from` leaves one alone that is in another
    (the user's own choice in Task Manager)."""
    handle = _k32.OpenProcess(0x0200 | 0x1000, False, pid)   # SET_INFORMATION | QUERY_LIMITED
    if not handle:
        return False
    try:
        now = _k32.GetPriorityClass(handle)
        if now == wanted:
            return True
        if only_from is not None and now != only_from:
            return False
        return bool(_k32.SetPriorityClass(handle, wanted))
    finally:
        _k32.CloseHandle(handle)


def raise_self() -> bool:
    return bool(_k32.SetPriorityClass(_k32.GetCurrentProcess(), ABOVE_NORMAL))


class Booster:
    """Follows the tab on screen. show()/hide() return at once: the process snapshot
    (~10 ms with 800 processes) runs on a worker thread, one at a time."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self._lock = threading.Lock()
        self._raised: dict[str, set[int]] = {}   # tab id -> CLI pids raised for it
        self._shown: dict[str, object] = {}      # tab id -> session on screen
        self._seen: dict[str, int | None] = {}   # tab id -> process root when last looked

    @staticmethod
    def _root(session) -> int | None:
        """Changes when the tab's process does (restart, wake, an SDK session connecting)."""
        try:
            return session.cli_pid if hasattr(session, "cli_pid") else session.pty.pid
        except Exception:
            return None

    def recheck(self, sessions: dict | None = None) -> None:
        """Called now and then (ws_server._sweep): a tab on screen with a new process, or one
        that was closed there (`sessions`: the open ones)."""
        for tab_id, session in list(self._shown.items()):
            if sessions is not None and sessions.get(tab_id) is not session:
                self.hide(session)
                continue
            root = self._root(session)
            if root is not None and root != self._seen.get(tab_id):
                self.show(session)

    def show(self, session) -> None:
        if self.enabled:
            self._shown[session.id] = session
            self._seen[session.id] = self._root(session)
            threading.Thread(target=self._show, args=(session,), name="priority", daemon=True).start()

    def hide(self, session) -> None:
        self._seen.pop(session.id, None)
        if self._shown.pop(session.id, None) is not None:
            threading.Thread(target=self._lower, args=(session.id,), name="priority", daemon=True).start()

    def _show(self, session) -> None:
        for wait in (0.0, *_RETRY_S):
            time.sleep(wait)
            if self._shown.get(session.id) is not session:
                return
            try:
                if self._raise(session):
                    return
            except Exception:
                return   # best effort: never a reason to disturb a tab

    def _raise(self, session) -> bool:
        """The app's own helpers, then the tab's CLI. False when there is no CLI yet."""
        tree = children_by_parent()
        for pid, name in tree.get(os.getpid(), ()):
            if name in _HOSTS:
                set_class(pid, ABOVE_NORMAL, NORMAL)
            elif name == _WEBVIEW:
                set_class(pid, ABOVE_NORMAL, NORMAL)
                for child, child_name in tree.get(pid, ()):
                    if child_name == _WEBVIEW:
                        set_class(child, ABOVE_NORMAL, NORMAL)
        pids = self._cli_pids(session, tree)
        with self._lock:
            if self._shown.get(session.id) is not session:
                return True
            for pid in pids:
                if set_class(pid, ABOVE_NORMAL, NORMAL):
                    self._raised.setdefault(session.id, set()).add(pid)
        return bool(pids)

    @staticmethod
    def _cli_pids(session, tree) -> list[int]:
        """The provider's process: what the tab's shell started, or an SDK session's CLI."""
        cli = getattr(session, "cli_pid", None)
        if cli:
            return [cli]
        try:
            shell = session.pty.pid
        except Exception:
            return []
        return [pid for pid, name in tree.get(shell, ()) if name not in _HOSTS]

    def _lower(self, tab_id: str) -> None:
        with self._lock:
            for pid in self._raised.pop(tab_id, ()):
                set_class(pid, NORMAL, ABOVE_NORMAL)
