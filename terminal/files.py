"""
Small file helpers shared by everything that keeps state on disk.

In a module of its own (standard library only) so the soft reload can bring in code that uses
them without a restart: terminal/hook_state.py is not reloadable (terminal/hot_reload.py).
"""

import os
from pathlib import Path

# Directories already created, by path. A mkdir per call was most of what a status read cost
# (three failing CreateDirectory calls per tab); writers recreate one that is gone.
_DIRS: dict = {}


def ensure_dir(d: Path) -> Path:
    key = str(d)
    if key not in _DIRS:
        d.mkdir(parents=True, exist_ok=True)
        _DIRS[key] = d
    return _DIRS[key]


def open_append(path):
    """open(path, "a"), recreating the directory when it was removed under a running app."""
    try:
        return open(path, "a", encoding="utf-8")
    except FileNotFoundError:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        return open(path, "a", encoding="utf-8")


def file_sig(path) -> tuple | None:
    """What identifies one version of a file, or None when it is not there. Every writer
    here replaces the file (temp + os.replace), so a new version is a new file id even when
    size and timestamp repeat."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)
