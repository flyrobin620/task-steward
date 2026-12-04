"""The update on closing Claude app: what the watcher reads in the process table, the task
definition and the configuration (DN033, CC033; T398)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.support import slack
from tsw import confedit
from tsw.config import DEFAULTS
from tsw.home import Home
from tsw.host import auto_update as au
from tsw.host import dashboard_service as ds
from tsw.host import processes
from tsw.host.processes import Proc

UC = "UC-HOST-013"
APP = r"C:\Programs\AnthropicClaude\app-18.1\claude.exe"
CLI = r"C:\Programs\Claude\claude-code\2.1\abc\claude.exe"


def proc(image: str | None, command: str | None, pid: int = 1) -> Proc:
    return Proc(pid=pid, image=image, command=command, started=None)


@pytest.mark.use_case(UC)
@pytest.mark.parametrize(
    ("image", "command", "main"),
    [
        (APP, f'"{APP}"', True),
        (APP, f'"{APP}" --type=renderer --user-data-dir=x', False),  # an Electron helper
        (APP, f'"{APP}" --type=crashpad-handler', False),
        (CLI, f"{CLI} --output-format stream-json --verbose", False),  # a session's CLI
        (APP, None, False),  # another user's process: nothing to read
        (r"C:\x\notclaude.exe", "notclaude.exe", False),
        (APP.upper(), f'"{APP.upper()}"', True),
    ],
)
def test_the_app_main_process_is_claude_without_type_or_output_format(
    image: str, command: str | None, main: bool
) -> None:
    assert au.is_app_main(proc(image, command)) is main


@pytest.mark.use_case(UC)
@pytest.mark.parametrize(
    ("command", "mcp"),
    [
        ("python -X utf8 -u C:/x/plugins/cache/t/t/abc/bin/tsw_launch.py mcp", True),
        ('python -X utf8 "C:\\x\\bin\\tsw_launch.py" mcp', True),
        ("python -X utf8 C:/x/bin/tsw_launch.py guard SessionStart", False),
        ("python -m tsw status serve --no-open", False),
        (None, False),
    ],
)
def test_a_sessions_tsw_mcp_server(command: str | None, mcp: bool) -> None:
    assert au.is_tsw_mcp(proc("python.exe", command)) is mcp


@pytest.mark.use_case(UC)
def test_a_workers_process_is_under_work_or_the_repositorys_gate(tmp_path: Path) -> None:
    home = Home(root=tmp_path / "data")
    work = str(home.root / "work" / "T1" / "a1" / "repo")
    venv = f"{work}\\.venv\\Scripts\\python.exe"
    assert au.is_worker(proc(venv, f"{venv} -m pytest"), home)
    assert au.is_worker(proc("python.exe", f"python {work}/build.py"), home)
    assert au.is_worker(proc("python.exe", "python -X utf8 tools/gate.py --results-dir x"), home)
    assert au.is_worker(proc("python.exe", "python tools\\live.py host-e2e drive"), home)
    assert not au.is_worker(proc("python.exe", "python -m tsw dashboard service"), home)
    # only under work/: the data directory's other folders are not a worker's
    assert not au.is_worker(proc("python.exe", f"python {home.root / 'workdeck'}\\x.py"), home)
    assert not au.is_worker(proc(None, None), home)


@pytest.mark.use_case(UC)
def test_the_service_runs_its_child_with_python_not_pythonw(tmp_path: Path) -> None:
    (tmp_path / "pythonw.exe").write_text("", encoding="utf-8")
    (tmp_path / "python.exe").write_text("", encoding="utf-8")
    assert au.child_python(str(tmp_path / "pythonw.exe")) == str(tmp_path / "python.exe")
    assert au.child_python(str(tmp_path / "python.exe")) == str(tmp_path / "python.exe")
    alone = tmp_path / "alone"
    alone.mkdir()
    (alone / "pythonw.exe").write_text("", encoding="utf-8")
    assert au.child_python(str(alone / "pythonw.exe")) == str(alone / "pythonw.exe")


@pytest.mark.use_case(UC)
def test_the_childs_result_and_error_are_its_last_json_lines() -> None:
    assert au._last_json('x\n{"a": 1}\n{"b": 2}\nend\n') == {"b": 2}  # pyright: ignore[reportPrivateUsage]
    assert au._last_json("{not json\nplain\n") is None  # pyright: ignore[reportPrivateUsage]
    assert au._last_json("[1]\n") is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.use_case(UC)
def test_the_task_starts_the_service_every_minute_from_its_registration() -> None:
    """A time trigger from the registration repeats every minute (T398 live: a logon trigger's
    repetition only starts at a logon, so a task registered later never repeated)."""
    when = datetime(2026, 12, 4, 20, 45, 3, 123456, tzinfo=timezone(timedelta(hours=8)))
    xml = ds.task_xml(
        user=r"D\u", command="pythonw.exe", arguments="-m tsw", workdir=r"C:\p", start=when
    )
    timer = xml[xml.index("<TimeTrigger>") : xml.index("</TimeTrigger>")]
    assert "<Interval>PT1M</Interval>" in timer and "<Duration>" not in timer  # without end
    # In UTC with its zone: Task Scheduler reads a time without one in the system's zone, which
    # on a remote desktop with time zone redirection is not the user's (T398 live).
    assert "<StartBoundary>2026-12-04T12:45:03Z</StartBoundary>" in timer
    # Task Scheduler's schema orders a trigger: Repetition, StartBoundary, ..., Enabled (review
    # r1 F2); a logon trigger's UserId comes last.
    assert timer.index("<Repetition>") < timer.index("<StartBoundary>") < timer.index("<Enabled>")
    logon = xml[xml.index("<LogonTrigger>") : xml.index("</LogonTrigger>")]
    assert "<Repetition>" not in logon and logon.index("<Enabled>") < logon.index("<UserId>")
    assert "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" in xml


@pytest.mark.use_case(UC)
def test_the_update_on_closing_the_app_is_on_by_default_and_a_permission_key() -> None:
    assert DEFAULTS["update"]["auto_on_app_close"] is True
    key = ("update", "auto_on_app_close")
    assert confedit.permission_keys({}, {}, [key]) == [key]
    assert confedit.permission_keys({}, {}, [("update", "reload")]) == []
    assert confedit.permission_keys({}, {}, [("update",)]) == [("update",)]  # the whole object


@pytest.mark.use_case(UC)
def test_the_real_process_table_lists_and_waits_for_this_users_processes() -> None:
    """The Win32 calls themselves (review r1 F1): without the stand-in, this test's own process
    and a child it starts. Elsewhere than Windows there is no table."""
    real: dict[str, str] = {}
    if sys.platform != "win32":
        assert processes.snapshot(real) == [] and not processes.supported(real)
        return
    me = os.getpid()
    name = Path(sys.executable).name
    found = {p.pid: p for p in processes.snapshot(real, names=[name])}
    assert me in found, sorted(found)
    own = found[me]
    assert own.image is not None and Path(own.image).name.lower() == name.lower()
    assert own.command and "pytest" in own.command
    assert own.started is not None and own.started <= time.time()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.5)"])
    try:
        assert processes.alive(real, [child.pid, me]) == [child.pid, me]
        assert processes.wait_exit(real, [child.pid], slack(10)) is True
        assert processes.alive(real, [child.pid]) == []
    finally:
        child.wait(slack(10))
