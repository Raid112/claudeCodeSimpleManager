"""
A pseudoconsole with nothing between the pipe and us.

pywinpty reads every pseudoconsole on two threads of its own and hands the text to a third, ours:
three thread switches for each frame a program draws, about 0.45 ms of CPU per frame and tab on a
busy machine. This is the same interface (winpty.PTY) straight on the ConPTY functions of the
conpty.dll that pywinpty ships, so the console host is the same build and the same behaviour:

- read(True) blocks in ReadFile with the GIL released, on the caller's thread, nothing else;
- the output pipe holds PIPE_BYTES, so a reader in no hurry (a tab off screen) can leave what the
  program writes there and take seconds of it in one read (PtySession.set_pace). The program only
  waits when the pipe is full.

terminal/pty_manager.py uses winpty.PTY itself when this cannot start.
"""

import codecs
import ctypes
import os
import threading
from ctypes import wintypes

PIPE_BYTES = 1024 * 1024
READ_BYTES = 64 * 1024

_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_STARTF_USESTDHANDLES = 0x00000100
_PSEUDOCONSOLE_ATTRIBUTE = 0x00020016
_STILL_ACTIVE = 259
_WAIT_TIMEOUT = 0x102

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_HANDLE, _DWORD, _BOOL = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
_PHANDLE, _PDWORD = ctypes.POINTER(_HANDLE), ctypes.POINTER(_DWORD)


class _StartupInfo(ctypes.Structure):
    _fields_ = [("cb", _DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", _DWORD), ("dwY", _DWORD), ("dwXSize", _DWORD),
                ("dwYSize", _DWORD), ("dwXCountChars", _DWORD), ("dwYCountChars", _DWORD),
                ("dwFillAttribute", _DWORD), ("dwFlags", _DWORD), ("wShowWindow", wintypes.WORD),
                ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", _HANDLE), ("hStdOutput", _HANDLE), ("hStdError", _HANDLE)]


class _StartupInfoEx(ctypes.Structure):
    _fields_ = [("StartupInfo", _StartupInfo), ("lpAttributeList", ctypes.c_void_p)]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [("hProcess", _HANDLE), ("hThread", _HANDLE),
                ("dwProcessId", _DWORD), ("dwThreadId", _DWORD)]


def _declare(name, restype, *argtypes):
    fn = getattr(_k32, name)
    fn.restype, fn.argtypes = restype, argtypes


_declare("CreatePipe", _BOOL, _PHANDLE, _PHANDLE, ctypes.c_void_p, _DWORD)
_declare("ReadFile", _BOOL, _HANDLE, ctypes.c_void_p, _DWORD, _PDWORD, ctypes.c_void_p)
_declare("WriteFile", _BOOL, _HANDLE, ctypes.c_char_p, _DWORD, _PDWORD, ctypes.c_void_p)
_declare("PeekNamedPipe", _BOOL, _HANDLE, ctypes.c_void_p, _DWORD, _PDWORD, _PDWORD, _PDWORD)
_declare("CancelIoEx", _BOOL, _HANDLE, ctypes.c_void_p)
_declare("CloseHandle", _BOOL, _HANDLE)
_declare("WaitForSingleObject", _DWORD, _HANDLE, _DWORD)
_declare("GetExitCodeProcess", _BOOL, _HANDLE, _PDWORD)
_declare("InitializeProcThreadAttributeList", _BOOL, ctypes.c_void_p, _DWORD, _DWORD,
         ctypes.POINTER(ctypes.c_size_t))
_declare("UpdateProcThreadAttribute", _BOOL, ctypes.c_void_p, _DWORD, ctypes.c_size_t,
         ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p)
_declare("DeleteProcThreadAttributeList", None, ctypes.c_void_p)
_declare("CreateProcessW", _BOOL, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
         _BOOL, _DWORD, ctypes.c_wchar_p, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p)

_dll = None


def _conpty():
    """pywinpty's conpty.dll (it starts the OpenConsole.exe beside it)."""
    global _dll
    if _dll is None:
        import winpty
        dll = ctypes.WinDLL(os.path.join(os.path.dirname(winpty.__file__), "conpty.dll"))
        # COORD by value is one 32-bit word: columns in the low half, rows in the high one.
        dll.CreatePseudoConsole.restype = ctypes.c_long
        dll.CreatePseudoConsole.argtypes = [_DWORD, _HANDLE, _HANDLE, _DWORD, ctypes.POINTER(ctypes.c_void_p)]
        dll.ResizePseudoConsole.restype = ctypes.c_long
        dll.ResizePseudoConsole.argtypes = [ctypes.c_void_p, _DWORD]
        dll.ReleasePseudoConsole.restype = ctypes.c_long
        dll.ReleasePseudoConsole.argtypes = [ctypes.c_void_p]
        dll.ClosePseudoConsole.restype = None
        dll.ClosePseudoConsole.argtypes = [ctypes.c_void_p]
        _dll = dll
    return _dll


def _coord(cols: int, rows: int) -> int:
    return (int(rows) & 0x7FFF) << 16 | (int(cols) & 0x7FFF)


def _last_error(what: str) -> OSError:
    return OSError(None, f"{what} failed: {ctypes.FormatError(ctypes.get_last_error()).strip()}")


class PTY:
    """The part of winpty.PTY this app uses."""

    def __init__(self, cols: int, rows: int):
        self.pid: int | None = None
        self._process = None
        self._console = ctypes.c_void_p()
        self._lock = threading.Lock()   # close() against everything that uses a handle
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._buffer = ctypes.create_string_buffer(READ_BYTES)
        child_in, self._in = self._pipe(0)
        self._out, child_out = self._pipe(PIPE_BYTES)
        try:
            hr = _conpty().CreatePseudoConsole(_coord(cols, rows), child_in, child_out, 0,
                                               ctypes.byref(self._console))
        finally:
            _k32.CloseHandle(child_in)
            _k32.CloseHandle(child_out)
        if hr < 0:
            self.close()
            raise OSError(None, f"CreatePseudoConsole failed: 0x{hr & 0xFFFFFFFF:08x}")

    @staticmethod
    def _pipe(size: int):
        read, write = _HANDLE(), _HANDLE()
        if not _k32.CreatePipe(ctypes.byref(read), ctypes.byref(write), None, size):
            raise _last_error("CreatePipe")
        return read, write

    def spawn(self, appname: str, cmdline: str | None = None, cwd: str | None = None,
              env: str | None = None) -> bool:
        """`env`: "A=1\\0B=2\\0" (pty_manager.build_child_env); None inherits ours."""
        size = ctypes.c_size_t()
        _k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        if not _k32.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)):
            raise _last_error("InitializeProcThreadAttributeList")
        try:
            if not _k32.UpdateProcThreadAttribute(attributes, 0, _PSEUDOCONSOLE_ATTRIBUTE, self._console,
                                                  ctypes.sizeof(ctypes.c_void_p), None, None):
                raise _last_error("UpdateProcThreadAttribute")
            info = _StartupInfoEx()
            info.StartupInfo.cb = ctypes.sizeof(info)
            # Without this a child of a process with redirected output writes there instead.
            info.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
            info.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
            started = _ProcessInformation()
            command = ctypes.create_unicode_buffer(f'"{appname}"' + (f" {cmdline.lstrip()}" if cmdline else ""))
            block = ctypes.create_unicode_buffer(env.rstrip("\0") + "\0\0") if env is not None else None
            if not _k32.CreateProcessW(None, command, None, None, False,
                                       _EXTENDED_STARTUPINFO_PRESENT | _CREATE_UNICODE_ENVIRONMENT,
                                       block, cwd, ctypes.byref(info), ctypes.byref(started)):
                raise _last_error("CreateProcess")
        finally:
            _k32.DeleteProcThreadAttributeList(attributes)
        _k32.CloseHandle(started.hThread)
        self._process, self.pid = started.hProcess, started.dwProcessId
        # The console now lives as long as the programs in it: when the last one ends the host
        # goes too, the pipe breaks and read(True) raises.
        _conpty().ReleasePseudoConsole(self._console)
        return True

    def read(self, blocking: bool = False) -> str:
        """What the program wrote. Blocks until there is something, or returns "" at once.
        Raises OSError once the console is gone (every process in it ended)."""
        out = self._out
        if out is None:
            raise OSError(None, "pseudoconsole closed")
        if not blocking:
            waiting = _DWORD()
            if not _k32.PeekNamedPipe(out, None, 0, None, ctypes.byref(waiting), None):
                raise _last_error("PeekNamedPipe")
            if not waiting.value:
                return ""
        got = _DWORD()
        if not _k32.ReadFile(out, self._buffer, READ_BYTES, ctypes.byref(got), None):
            raise _last_error("ReadFile")
        return self._decoder.decode(ctypes.string_at(self._buffer, got.value))

    def write(self, text: str) -> int:
        data, done = text.encode("utf-8", "replace"), _DWORD()
        with self._lock:
            if self._in is None:
                raise OSError(None, "pseudoconsole closed")
            sent = 0
            while sent < len(data):
                part = data[sent:sent + READ_BYTES]
                if not _k32.WriteFile(self._in, part, len(part), ctypes.byref(done), None):
                    raise _last_error("WriteFile")
                sent += done.value
        return len(text)

    def set_size(self, cols: int, rows: int) -> None:
        with self._lock:
            if not self._console:
                raise OSError(None, "pseudoconsole closed")
            hr = _conpty().ResizePseudoConsole(self._console, _coord(cols, rows))
        if hr < 0:
            raise OSError(None, f"ResizePseudoConsole failed: 0x{hr & 0xFFFFFFFF:08x}")

    def isalive(self) -> bool:
        return self._process is not None and _k32.WaitForSingleObject(self._process, 0) == _WAIT_TIMEOUT

    def get_exitstatus(self) -> int | None:
        code = _DWORD()
        if self._process is None or not _k32.GetExitCodeProcess(self._process, ctypes.byref(code)):
            return None
        return None if code.value == _STILL_ACTIVE and self.isalive() else code.value

    def cancel_io(self) -> bool:
        """Makes a read(True) blocked on another thread fail."""
        out = self._out
        return out is not None and bool(_k32.CancelIoEx(out, None))

    def close(self) -> None:
        """Ends the console and whatever still runs in it. Not while a read is in progress:
        cancel_io() first."""
        with self._lock:
            console, self._console = self._console, ctypes.c_void_p()
            handles = [self._in, self._out, self._process]
            self._in = self._out = self._process = None
        # The pipes first: an older console host waits, on close, for its last output to be read.
        for handle in handles[:2]:
            if handle is not None:
                _k32.CloseHandle(handle)
        if console:
            _conpty().ClosePseudoConsole(console)
        if handles[2] is not None:
            _k32.CloseHandle(handles[2])

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass   # interpreter shutting down
