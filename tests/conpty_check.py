"""terminal/conpty.py against real child processes: text, size, environment, exit, cancel, close.

python tests/conpty_check.py
"""
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["LOCALAPPDATA"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psutil  # noqa: E402

from terminal import conpty  # noqa: E402
from terminal.pty_manager import build_child_env  # noqa: E402

_ESCAPES = re.compile(r"\x1b\][^\x07]*\x07|\x1b\[[0-9;?]*[ -/]*[@-~]")


class Child:
    def __init__(self, code: str, env=None, cols=100, rows=30):
        self.pty = conpty.PTY(cols, rows)
        script = Path(tempfile.mkdtemp()) / "child.py"
        script.write_text(code, encoding="utf-8")
        self.pty.spawn(sys.executable, cmdline=f' -u "{script}"', cwd=str(script.parent), env=env)
        self.raw, self.ended = "", threading.Event()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            while True:
                self.raw += self.pty.read(True)
        except OSError:
            self.ended.set()

    @property
    def text(self):
        return _ESCAPES.sub("", self.raw)

    def wait_for(self, text, seconds=20.0):
        end = time.monotonic() + seconds
        while text not in self.text:
            assert time.monotonic() < end, f"{text!r} not in {self.text!r}"
            time.sleep(0.01)


def test_text_size_environment_and_exit():
    env = build_child_env(os.environ, "tab1", "key1", {"CM_CHECK": "valor çãé"})
    child = Child(
        "import os, sys\n"
        "print('tty', sys.stdin.isatty(), sys.stdout.isatty())\n"
        "print('olá 漢字 😀', os.environ['CM_CHECK'], os.environ['CLAUDEMANAGER_TAB'])\n"
        "print('size', *os.get_terminal_size())\n"
        "print('got', input())\n"
        "print('size', *os.get_terminal_size())\n"
        "sys.exit(7)\n", env=env)
    child.wait_for("size 100 30")
    assert "tty True True" in child.text
    assert "olá 漢字 😀 valor çãé tab1" in child.text, child.text
    assert child.pty.isalive() and child.pty.get_exitstatus() is None
    child.pty.set_size(70, 20)
    child.pty.write("ção\r")
    child.wait_for("got ção")
    child.wait_for("size 70 20")
    assert child.ended.wait(15), "the read must fail when the program ends"
    assert not child.pty.isalive() and child.pty.get_exitstatus() == 7
    child.pty.close()
    child.pty.close()   # twice is harmless


def test_a_read_without_blocking_and_a_cancelled_one():
    pty = conpty.PTY(80, 25)
    try:
        pty.spawn(sys.executable, cmdline=' -c "import time; time.sleep(60)"', cwd=tempfile.gettempdir())
        end = time.monotonic() + 5
        while pty.read() and time.monotonic() < end:   # what the console prints on its own
            time.sleep(0.2)
        t0 = time.monotonic()
        assert pty.read() == "" and time.monotonic() - t0 < 0.5
        failed = threading.Event()

        def read():
            try:
                while True:
                    pty.read(True)
            except OSError:
                failed.set()

        threading.Thread(target=read, daemon=True).start()
        end = time.monotonic() + 5
        while not failed.is_set() and time.monotonic() < end:
            pty.cancel_io()
            time.sleep(0.02)
        assert failed.is_set()
    finally:
        pty.close()


def test_close_ends_the_program():
    child = Child("import time\nprint('up')\ntime.sleep(120)\n")
    child.wait_for("up")
    program = psutil.Process(child.pty.pid)
    while child.reader.is_alive():
        child.pty.cancel_io()
        child.reader.join(0.02)
    child.pty.close()
    program.wait(10)   # raises TimeoutExpired if it lived on
    try:
        child.pty.write("x")
        raise AssertionError("a closed console must refuse input")
    except OSError:
        pass


def test_a_program_that_does_not_exist():
    pty = conpty.PTY(80, 25)
    try:
        pty.spawn(r"C:\no\such\program.exe")
        raise AssertionError("must raise")
    except OSError:
        pass
    finally:
        pty.close()


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name, flush=True)
    print("conpty_check: ok", flush=True)
    os._exit(0)   # daemon readers
