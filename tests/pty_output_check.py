"""PtySession's output by event (add_output_listener) and at a pace (set_pace), over a fake PTY
whose pipe is bounded like the real one: a program that fills it waits for its reader.

python tests/pty_output_check.py
"""
import collections
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["LOCALAPPDATA"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from terminal import conpty, pty_manager  # noqa: E402


class FakePTY:
    """read(True) blocks; put() is the program writing, and blocks while the pipe is full."""

    pid = 0

    def __init__(self, cols, rows):
        self._cond = threading.Condition()
        self._pipe = collections.deque()
        self._size = 0
        self._cancelled = False
        self.alive = True
        self.reads = 0
        self.written = []

    def spawn(self, *args, **kwargs):
        return True

    def put(self, text):
        with self._cond:
            while self._size + len(text) > conpty.PIPE_BYTES:
                self._cond.wait()
            self._pipe.append(text)
            self._size += len(text)
            self._cond.notify_all()

    def end(self):
        with self._cond:
            self.alive = False
            self._cond.notify_all()

    def read(self, blocking=False):
        with self._cond:
            while blocking and not self._pipe and self.alive and not self._cancelled:
                self._cond.wait()
            if not self._pipe:
                if not self.alive or self._cancelled:
                    self._cancelled = False
                    raise OSError("gone")
                return ""
            self.reads += 1
            out, room = [], conpty.READ_BYTES
            while self._pipe and room:
                piece = self._pipe.popleft()
                if len(piece) > room:
                    self._pipe.appendleft(piece[room:])
                    piece = piece[:room]
                out.append(piece)
                room -= len(piece)
            text = "".join(out)
            self._size -= len(text)
            self._cond.notify_all()
            return text

    def isalive(self):
        return self.alive

    def write(self, text):
        self.written.append(text)

    def cancel_io(self):
        with self._cond:
            self._cancelled = True
            self._cond.notify_all()


class FakeWinpty:
    PTY = FakePTY


pty_manager.winpty = FakeWinpty


class Tab:
    """A session with a listener that reads at once, like the websocket task does."""

    def __init__(self, live=0.0):
        pty_manager.STARTUP_LIVE_S = live
        self.session = pty_manager.PtySession("tab1", "g", tempfile.gettempdir(), 80, 24, terminal_type="powershell")
        self.got, self.signals = [], 0
        self.session.add_output_listener(self.on_output)

    def on_output(self):
        self.signals += 1
        self.got.append((time.monotonic(), self.session.read()))

    @property
    def text(self):
        return "".join(t for _, t in self.got)

    def wait(self, condition, seconds=10.0):
        end = time.monotonic() + seconds
        while not condition():
            assert time.monotonic() < end, (self.signals, len(self.text))
            time.sleep(0.002)


def test_output_arrives_as_it_is_printed():
    tab = Tab()
    for i in range(5):
        tab.session.pty.put(f"line {i}\n")
        tab.wait(lambda: f"line {i}\n" in tab.text)
    assert tab.text == "".join(f"line {i}\n" for i in range(5))
    tab.session.kill()


def test_nobody_reading_holds_the_program_at_the_limit():
    limit, pty_manager.OUTPUT_BUFFER_MAX = pty_manager.OUTPUT_BUFFER_MAX, 1000
    try:
        session = pty_manager.PtySession("tab1", "g", tempfile.gettempdir(), 80, 24, terminal_type="powershell")
        signals = []
        session.add_output_listener(lambda: signals.append(1))
        for _ in range(50):
            session.pty.put("x" * 100)
            time.sleep(0.002)
        time.sleep(0.2)
        assert len(signals) == 1, "one signal until somebody reads"
        assert 1000 < session._out_pending < 5000
        total, end = 0, time.monotonic() + 5
        while total < 5000 and time.monotonic() < end:
            total += len(session.read())
            time.sleep(0.005)
        assert total == 5000
        session.kill()
    finally:
        pty_manager.OUTPUT_BUFFER_MAX = limit


def test_off_screen_a_spinner_costs_one_delivery_per_beat():
    tab = Tab()
    tab.session.set_pace(1.0)
    stop = time.monotonic() + 3.2
    frames = 0
    while time.monotonic() < stop:
        frames += 1
        tab.session.pty.put(f"<{frames}>")
        time.sleep(0.02)
    tab.wait(lambda: f"<{frames}>" in tab.text)
    assert frames > 80 and tab.signals <= 9, (frames, tab.signals)   # 0.25, 0.5, then every second
    assert tab.text == "".join(f"<{i}>" for i in range(1, frames + 1)), "nothing lost, in order"

    # Back on screen: what it has comes at once, then as it is printed.
    tab.session.pty.put("hidden")
    time.sleep(0.05)
    t0 = time.monotonic()
    tab.session.set_pace(0.0)
    tab.wait(lambda: "hidden" in tab.text)
    assert time.monotonic() - t0 < 0.2
    for i in range(3):
        t0 = time.monotonic()
        tab.session.pty.put(f"now{i}")
        tab.wait(lambda: f"now{i}" in tab.text)
        assert time.monotonic() - t0 < 0.2
    tab.session.kill()


def test_a_flood_off_screen_never_waits_for_its_reader():
    tab = Tab()
    tab.session.set_pace(5.0)
    tab.session.pty.put("quiet before")
    time.sleep(0.4)
    piece, count = "y" * 12_000, 700   # 8 MB, eight times the pipe
    t0 = time.monotonic()
    for _ in range(count):
        tab.session.pty.put(piece)
        time.sleep(0.0002)
    took = time.monotonic() - t0
    tab.session.pty.put("END")
    tab.wait(lambda: "END" in tab.text, 12)
    assert took < 4.0, f"the program waited for its reader: {took:.1f}s"
    assert len(tab.text) == len("quiet before") + count * len(piece) + 3
    tab.session.kill()


def test_a_program_that_just_started_is_read_live():
    tab = Tab(live=20.0)
    tab.session.set_pace(5.0)
    for i in range(10):
        t0 = time.monotonic()
        tab.session.pty.put(f"q{i}")
        tab.wait(lambda: f"q{i}" in tab.text)
        assert time.monotonic() - t0 < 0.25, "a program asking the terminal something waits for the answer"
    tab.session.kill()


def test_the_end_of_the_program_is_announced():
    tab = Tab()
    changed = threading.Event()
    tab.session.on_change = changed.set
    tab.session.pty.put("bye")
    tab.wait(lambda: "bye" in tab.text)
    before = tab.signals
    tab.session.pty.end()
    assert changed.wait(5)
    assert tab.signals > before and not tab.session.is_alive


def test_kill_ends_a_reader_that_is_resting():
    tab = Tab()
    tab.session.set_pace(5.0)
    for i in range(3):
        tab.session.pty.put("x")
        time.sleep(0.4)
    reader = tab.session._reader
    t0 = time.monotonic()
    tab.session.kill()
    reader.join(3)
    assert not reader.is_alive() and time.monotonic() - t0 < 2
    assert tab.session.pty is None, "the last reference closes the console"


def test_a_replaced_process_does_not_print_into_the_next_one():
    tab = Tab()
    old = tab.session.pty
    old.put("old")
    tab.wait(lambda: "old" in tab.text)
    reader = tab.session._reader
    tab.session.restart(80, 24)          # nothing ended the old console: a detached child holds it
    assert not reader.is_alive() and reader.pty is None, "the last reference closes the console"
    old.put("ghost")
    tab.session.pty.put("new")
    tab.wait(lambda: "new" in tab.text)
    time.sleep(0.1)
    assert "ghost" not in tab.text
    reader = tab.session._reader
    tab.session.terminal_type, tab.session.claude_session_id = "claude", "c1"
    tab.session.set_pace(5.0)            # and one that rests between two reads
    assert tab.session.suspend()
    assert not reader.is_alive()
    tab.session.kill()


def test_the_dialog_check_sees_what_is_still_in_the_pipe():
    tab = Tab()
    tab.session.set_pace(5.0)
    for i in range(3):   # its reader is resting by now
        tab.session.pty.put("x")
        time.sleep(0.3)
    tab.session.pty.put("Do you want to proceed?")
    assert tab.session.permission_dialog_shown(None)
    tab.session.kill()


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
    print("pty_output_check: ok")
