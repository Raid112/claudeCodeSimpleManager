"""Priority of the tab on screen (terminal/priority.py), on real processes started here.

python tests/priority_check.py
"""
import os
import subprocess
import sys
import time
import types

import psutil

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from terminal import priority  # noqa: E402
from terminal.priority import ABOVE_NORMAL, NORMAL, Booster, set_class  # noqa: E402

HIGH = 0x80
QUIET = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "creationflags": subprocess.CREATE_NO_WINDOW}
SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


def until(condition, seconds=8.0):
    end = time.time() + seconds
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


def nice(pid):
    return psutil.Process(pid).nice()


started = []
try:
    one = subprocess.Popen(SLEEP, **QUIET)
    started.append(one.pid)
    assert set_class(one.pid, ABOVE_NORMAL, NORMAL) and nice(one.pid) == ABOVE_NORMAL
    assert set_class(one.pid, NORMAL, ABOVE_NORMAL) and nice(one.pid) == NORMAL
    psutil.Process(one.pid).nice(HIGH)
    assert not set_class(one.pid, ABOVE_NORMAL, NORMAL), "a class the user chose is left alone"
    assert nice(one.pid) == HIGH
    assert not set_class(0x7FFFFFF0, ABOVE_NORMAL), "a pid that is not there is not an error"

    # A tab: shell -> CLI. The shell of the tab stays as it is, its child follows the screen.
    shell = subprocess.Popen([sys.executable, "-c",
                              "import subprocess,sys; subprocess.run([sys.executable,'-c','import time; time.sleep(60)'])"], **QUIET)
    started.append(shell.pid)
    assert until(lambda: any(c.name().lower().startswith("python") for c in psutil.Process(shell.pid).children()))
    cli = [c.pid for c in psutil.Process(shell.pid).children() if c.name().lower().startswith("python")]
    started += cli
    tab = types.SimpleNamespace(id="t1", pty=types.SimpleNamespace(pid=shell.pid))

    booster = Booster()
    booster.show(tab)
    assert until(lambda: all(nice(p) == ABOVE_NORMAL for p in cli)), "CLI of the tab on screen"
    assert nice(shell.pid) == NORMAL
    booster.hide(tab)
    assert until(lambda: all(nice(p) == NORMAL for p in cli)), "back when it leaves the screen"

    sdk = types.SimpleNamespace(id="t2", cli_pid=None)
    booster.show(sdk)          # not connected yet
    sdk.cli_pid = cli[0]
    booster.recheck()          # the sweep finds the process that appeared
    assert until(lambda: nice(cli[0]) == ABOVE_NORMAL)
    booster.hide(sdk)
    assert until(lambda: nice(cli[0]) == NORMAL)

    booster.show(sdk)
    booster.recheck({"t2": sdk})
    assert "t2" in booster._shown
    booster.recheck({})        # closed while on screen
    assert not booster._shown and until(lambda: nice(cli[0]) == NORMAL)

    off = Booster(enabled=False)
    off.show(tab)
    time.sleep(0.3)
    assert nice(cli[0]) == NORMAL, "priority_boost: false"
finally:
    for pid in reversed(started):
        try:
            psutil.Process(pid).kill()
        except psutil.Error:
            pass
print("priority: ok")
