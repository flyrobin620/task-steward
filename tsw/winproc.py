"""Child processes without console windows on Windows (T371, T398).

A console program (git, schtasks, gh, python) started from a process that has no console of its
own gets a new console window, which flashes on the screen: the hosted Dashboard service runs
under ``pythonw`` (Task Scheduler starts it), and its watcher starts git and ``schtasks`` each time
Claude app closes (CC006 §11.6). :func:`no_window` gives the ``creationflags`` for those children:
``CREATE_NO_WINDOW`` where this process has no console, so the child gets a hidden console its own
children inherit; ``0`` where it has one (a terminal, a session's command line), so the child
shares it and its output still reaches the terminal. Elsewhere than Windows, always ``0``.
"""

from __future__ import annotations

import sys

CREATE_NO_WINDOW = 0x08000000


def no_window() -> int:
    """``creationflags`` for a console child of this process (see the module docstring)."""
    if sys.platform != "win32":
        return 0
    return 0 if _has_console() else CREATE_NO_WINDOW


def _has_console() -> bool:
    if sys.platform != "win32":
        return True
    import ctypes  # noqa: PLC0415  (Windows only)

    return bool(ctypes.WinDLL("kernel32").GetConsoleWindow())
