"""Child processes without console windows (T398: the Dashboard service's watcher opened a window
for every git and ``schtasks`` it ran when Claude app closed)."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support import slack
from tsw import winproc

UC = "UC-HOST-013"
ROOT = Path(__file__).resolve().parents[2]
# Run by the user in a terminal (tsw setup): their children share the terminal's console.
TERMINAL_ONLY = ("tsw/setup/",)


@pytest.mark.use_case(UC)
def test_no_window_only_where_this_process_has_no_console(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(winproc, "_has_console", lambda: True)
    assert winproc.no_window() == 0  # a terminal: the child's output reaches it
    monkeypatch.setattr(winproc, "_has_console", lambda: False)
    expected = winproc.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    assert winproc.no_window() == expected


@pytest.mark.use_case(UC)
def test_a_process_without_a_console_starts_its_children_without_windows(tmp_path: Path) -> None:
    """``pythonw``, as Task Scheduler starts the Dashboard service, really has no console."""
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if sys.platform != "win32" or not pythonw.is_file():
        assert winproc.no_window() == 0
        return
    out = tmp_path / "flags.txt"
    code = (
        "import sys; from pathlib import Path; from tsw.winproc import no_window; "
        f"Path({str(out)!r}).write_text(str(no_window()), encoding='utf-8')"
    )
    subprocess.run([str(pythonw), "-c", code], cwd=str(ROOT), timeout=slack(60), check=True)
    assert int(out.read_text(encoding="utf-8")) == winproc.CREATE_NO_WINDOW


def _calls_without_flags(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    missing: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        target = node.func
        if not (
            isinstance(target.value, ast.Name)
            and target.value.id == "subprocess"
            and target.attr in ("run", "Popen", "call", "check_call", "check_output")
        ):
            continue
        named = {k.arg for k in node.keywords}
        # ``**kwargs`` passes the caller's flags (tsw.review.process.ProcessTree).
        if "creationflags" not in named and None not in named:
            missing.append(node.lineno)
    return missing


@pytest.mark.use_case(UC)
def test_every_child_process_of_the_runtime_says_how_it_opens_a_console() -> None:
    """Each ``subprocess`` call in ``tsw/`` passes ``creationflags`` (``no_window()`` or a fixed
    value), so a call added later cannot bring the windows back."""
    found: dict[str, list[int]] = {}
    for path in sorted((ROOT / "tsw").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(TERMINAL_ONLY):
            continue
        missing = _calls_without_flags(path)
        if missing:
            found[rel] = missing
    assert found == {}


CHAIN = """\
import ctypes, subprocess, sys
from pathlib import Path
from tsw.winproc import CREATE_NO_WINDOW, no_window

out = Path(sys.argv[1])
step = sys.argv[2]
attached = (ctypes.c_uint32 * 8)()
count = ctypes.WinDLL("kernel32").GetConsoleProcessList(attached, 8)
with out.open("a", encoding="utf-8") as stream:
    stream.write(f"{step} {no_window()} {count}\\n")
if step == "service":  # the Dashboard service starts the update (auto_update.Watcher._tsw)
    flags = CREATE_NO_WINDOW
    subprocess.run([sys.executable.replace("pythonw", "python"), __file__, str(out), "update"],
                   creationflags=flags, check=True)
elif step == "update":  # the update starts the pulled version (self_update.rerun)
    subprocess.run([sys.executable, __file__, str(out), "rerun"], creationflags=0, check=True)
"""


@pytest.mark.use_case(UC)
def test_the_service_update_and_rerun_chain_opens_no_console_window(tmp_path: Path) -> None:
    """Measured on the real console API: the service (``pythonw``) has no console and starts the
    update without a window; the update has a console without a window, and the rerun it starts
    attaches to that console instead of opening one (review r4, Copilot)."""
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if sys.platform != "win32" or not pythonw.is_file():
        assert winproc.no_window() == 0
        return
    script = tmp_path / "chain.py"
    script.write_text(CHAIN, encoding="utf-8")
    out = tmp_path / "chain.txt"
    subprocess.run(
        [str(pythonw), str(script), str(out), "service"],
        cwd=str(ROOT),
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        timeout=slack(60),
        check=True,
    )
    rows = {line.split()[0]: line.split()[1:] for line in out.read_text("utf-8").splitlines()}
    assert rows["service"] == [str(winproc.CREATE_NO_WINDOW), "0"]  # no console
    # The update has a console of its own, without a window (a venv's python.exe is a launcher
    # running the interpreter on the same console, so more than one process may be on it).
    assert rows["update"][0] == "0" and int(rows["update"][1]) >= 1
    # The rerun attaches to the update's console (more processes on it), opening no window.
    assert rows["rerun"][0] == "0" and int(rows["rerun"][1]) > int(rows["update"][1])
