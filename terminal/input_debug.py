r"""
Terminal input/output boundary logging.

Input boundaries (`ws->pty`, `pty-write`) are ALWAYS logged to a rotating file —
they only fire on user keystrokes, so the volume is tiny and it's exactly what we
need to diagnose input bugs (e.g. arrow-key escape sequences).

The output boundary (`pty->ws`) fires on every PTY output chunk (spinner, redraws,
full stream) and would flood the log, so it stays opt-in behind an env var.

Log file: %LOCALAPPDATA%\ClaudeManager\logs\terminal-io.log  (rotates to .old at 5 MB)
"""

import atexit
import os
import threading
import time


def _truthy(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


# Output (pty->ws) floods the log; keep it opt-in. Input is cheap → always on.
LOG_OUTPUT = _truthy("CLAUDE_MANAGER_DEBUG_OUTPUT")
# Escape hatch to silence input logging too, if ever needed.
LOG_INPUT = not _truthy("CLAUDE_MANAGER_DEBUG_OFF")

_LOG_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
    "ClaudeManager",
    "logs",
)
_LOG_FILE = os.path.join(_LOG_DIR, "terminal-io.log")
_MAX_BYTES = 5 * 1024 * 1024  # rotate at 5 MB


# A line used to cost makedirs + exists + getsize + open + write + close, twice per keystroke
# and on the event loop that carries the keystroke. Lines now queue and one short-lived thread
# writes them together: the first after FLUSH_S of quiet goes out at once, the rest of a burst
# together FLUSH_S later. The file is closed between flushes, so it can be moved or deleted.
FLUSH_S = 2.0
_pending: list[str] = []
_lock = threading.Lock()
_flusher: threading.Thread | None = None


def _write_line(line: str):
    global _flusher
    with _lock:
        _pending.append(line)
        if _flusher is not None:
            return
        _flusher = threading.Thread(target=_flush_loop, name="terminal-io-log", daemon=True)
        thread = _flusher
    try:
        thread.start()
    except RuntimeError:  # interpreter shutting down
        with _lock:
            _flusher = None
        flush()


def _flush_loop():
    """Write what is queued, wait, and end once a wait brought nothing new."""
    global _flusher
    while True:
        flush()
        time.sleep(FLUSH_S)
        with _lock:
            if not _pending:
                _flusher = None
                return


def flush():
    with _lock:
        lines, _pending[:] = list(_pending), []
    if not lines:
        return
    try:
        try:
            if os.path.getsize(_LOG_FILE) > _MAX_BYTES:
                os.replace(_LOG_FILE, _LOG_FILE + ".old")
        except OSError:
            pass
        try:
            f = open(_LOG_FILE, "a", encoding="utf-8")
        except FileNotFoundError:
            os.makedirs(_LOG_DIR, exist_ok=True)
            f = open(_LOG_FILE, "a", encoding="utf-8")
        with f:
            f.write("\n".join(lines) + "\n")
    except OSError:
        pass


atexit.register(flush)


_CTRL_NAMES = {0x0d: "\\r", 0x0a: "\\n", 0x09: "\\t", 0x08: "\\b", 0x7f: "\\x7f"}


def _redact(text: str) -> str:
    """Show control/escape sequences literally; redact printable text to a count.

    Arrow keys, Esc, Enter, Ctrl+X and paste markers stay visible (e.g. `\\x1b[A`,
    `\\x1b[200~<42c>\\x1b[201~`), but whatever the user types/pastes as message
    content is reduced to `<N c>` so it never lands in the log.
    """
    out = []
    run = 0
    esc = 0  # remaining bytes of an in-progress escape sequence to show verbatim

    def flush():
        nonlocal run
        if run:
            out.append(f"<{run}c>")
            run = 0

    for ch in text:
        o = ord(ch)
        if o == 0x1b:
            flush()
            out.append("\\x1b")
            esc = 8
        elif o < 0x20 or o == 0x7f:
            flush()
            out.append(_CTRL_NAMES.get(o, f"\\x{o:02x}"))
            esc = 0
        elif esc > 0:
            out.append(ch)
            was_introducer = esc == 8  # first byte after ESC (`[`, `O`, …) never terminates
            esc -= 1
            if not was_introducer and (ch.isalpha() or ch == "~"):  # CSI/SS3 final byte
                esc = 0
        else:
            run += 1
    flush()
    return "".join(out)


def log_input_boundary(boundary: str, data: str, **extra):
    is_output = boundary == "pty->ws"
    if is_output and not LOG_OUTPUT:
        return
    if not is_output and not LOG_INPUT:
        return

    text = data if isinstance(data, str) else str(data)
    preview = _redact(text)[:200]

    details = ", ".join(
        [f"chars={len(text)}", f"preview='{preview}'"]
        + [f"{key}={value!r}" for key, value in extra.items()]
    )
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    _write_line(f"{ts} [{boundary}] {details}")


def log_output_summary(session_id, chunks: int, chars: int, window_s: float):
    """Cheap always-on trail of PTY output: one line per window with traffic. Enough to
    tell "Claude stopped emitting" from "output flows but the screen doesn't move"."""
    if not LOG_INPUT:
        return
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    _write_line(f"{ts} [pty->ws.sum] chunks={chunks}, chars={chars}, window={window_s:.1f}s, session_id={session_id!r}")
