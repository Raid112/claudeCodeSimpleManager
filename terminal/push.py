"""
Change notifications for the UI: what replaced its polls.

The frontend used to ask for everything on a timer (tab states and pending approvals every
2 s, tasks and closed tabs every 5 s), about four bridge calls a second for as long as the app
was open, nearly all answering "nothing changed". Here a change is what starts the work:

- PushHub.notify(topic) is called by whoever changes something only this process knows (a tab
  opened, exited, suspended; the mod's hello and usage).
- DirWatcher turns writes under the data dir into the same call. It covers what other
  processes write (the hooks run in their own) and needs no cooperation from the writers.

terminal/ws_server.py serves the result on one more websocket (PUSH_ID), and the frontend
keeps a slow poll as a safety net. Topics carry no data: the subscriber reads the current
state when it is ready to send it, so a burst of changes collapses into one message.
"""

import ctypes
import re
import threading
from ctypes import wintypes

PUSH_ID = "_push"   # path of the push socket, where a tab's has its id
TOPICS = ("terminals", "work_items", "closed_tabs", "decisions")   # what the page gets
EVENTS = "events"   # a tab's event log grew: for the Hermes publisher, which reads it

_BY_PATH = (
    (re.compile(r"state\\[^\\]+\.json", re.I), "terminals"),
    (re.compile(r"work_items\.json", re.I), "work_items"),
    (re.compile(r"recent_closed\.json", re.I), "closed_tabs"),
    (re.compile(r"agent-decisions\\events-[^\\]+\.jsonl", re.I), "decisions"),
    (re.compile(r"events\\events-[^\\]+\.jsonl", re.I), EVENTS),
)


def topic_of(relative_path: str) -> str | None:
    """The topic a file under the data dir belongs to (None: temp files, logs, the rest)."""
    return next((topic for rx, topic in _BY_PATH if rx.fullmatch(relative_path)), None)


class PushHub:
    def __init__(self):
        self._listeners: list = []
        self._lock = threading.Lock()

    def subscribe(self, listener) -> None:
        """`listener(topic)` runs on the notifying thread: it must only hand over."""
        with self._lock:
            self._listeners.append(listener)

    def unsubscribe(self, listener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def notify(self, topic: str) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(topic)
            except Exception:
                pass


class DirWatcher:
    """Calls `on_path(relative_path)` for everything created, renamed or written under a
    directory, and `on_path(None)` when Windows dropped the details (too many at once).
    One thread blocked in ReadDirectoryChangesW: no wakeups while nothing is written."""

    _FILTER = 0x1 | 0x8 | 0x10          # FILE_NAME (creations, renames), SIZE, LAST_WRITE
    _OPEN_FLAGS = 0x02000000            # FILE_FLAG_BACKUP_SEMANTICS: opens a directory

    def __init__(self, directory, on_path):
        self._directory = str(directory)
        self._on_path = on_path
        self._handle = None
        self._stopped = False
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k32.CreateFileW.restype = wintypes.HANDLE
        self._k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                          wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        self._k32.ReadDirectoryChangesW.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID, wintypes.LPVOID]
        self._k32.CancelIoEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
        self._k32.CloseHandle.argtypes = [wintypes.HANDLE]

    def start(self) -> bool:
        """False when the directory cannot be watched (see WebSocketServer.watched)."""
        handle = self._k32.CreateFileW(self._directory, 0x1, 0x1 | 0x2 | 0x4, None, 3,
                                       self._OPEN_FLAGS, None)
        if handle is None or handle == wintypes.HANDLE(-1).value:
            return False
        self._handle = handle
        threading.Thread(target=self._run, name="data-dir-watcher", daemon=True).start()
        return True

    @property
    def running(self) -> bool:
        return self._handle is not None

    def stop(self) -> None:
        self._stopped = True
        if self._handle is not None:
            self._k32.CancelIoEx(self._handle, None)

    def _run(self) -> None:
        buf = ctypes.create_string_buffer(32 * 1024)
        got = wintypes.DWORD()
        handle = self._handle
        try:
            while not self._stopped:
                if not self._k32.ReadDirectoryChangesW(handle, buf, len(buf), True, self._FILTER,
                                                       ctypes.byref(got), None, None):
                    return
                for path in self._paths(buf.raw[:got.value]):
                    try:
                        self._on_path(path)
                    except Exception:
                        pass
        finally:
            self._handle = None
            self._k32.CloseHandle(handle)

    @staticmethod
    def _paths(data: bytes) -> list:
        """The distinct paths in a FILE_NOTIFY_INFORMATION buffer; [None] for an empty one."""
        if not data:
            return [None]
        paths, offset = {}, 0
        while True:
            step = int.from_bytes(data[offset:offset + 4], "little")
            size = int.from_bytes(data[offset + 8:offset + 12], "little")
            paths[data[offset + 12:offset + 12 + size].decode("utf-16-le", "replace")] = True
            if not step:
                return list(paths)
            offset += step


def watch_data_dir(hub: PushHub, directory) -> DirWatcher | None:
    """Turn every relevant write under the data dir into hub.notify(topic)."""
    def on_path(path):
        for topic in ((*TOPICS, EVENTS) if path is None else (topic_of(path),)):
            if topic is not None:
                hub.notify(topic)

    watcher = DirWatcher(directory, on_path)
    return watcher if watcher.start() else None
