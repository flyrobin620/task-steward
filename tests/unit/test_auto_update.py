"""The update on closing Claude app: what the watcher reads in the process table, the task
definition and the configuration (DN006 §9.8.3, CC006 §11.6; T398)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tsw import confedit
from tsw.config import DEFAULTS
from tsw.home import Home
from tsw.host import auto_update as au
from tsw.host import dashboard_service as ds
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
def test_the_task_repeats_its_logon_trigger_every_minute() -> None:
    xml = ds.task_xml(user="D\\u", command="pythonw.exe", arguments="-m tsw", workdir="C:\\p")
    trigger = xml[xml.index("<LogonTrigger>") : xml.index("</LogonTrigger>")]
    assert "<Repetition>" in trigger and "<Interval>PT1M</Interval>" in trigger
    assert "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" in xml


@pytest.mark.use_case(UC)
def test_the_update_on_closing_the_app_is_on_by_default_and_a_permission_key() -> None:
    assert DEFAULTS["update"]["auto_on_app_close"] is True
    key = ("update", "auto_on_app_close")
    assert confedit.permission_keys({}, {}, [key]) == [key]
    assert confedit.permission_keys({}, {}, [("update", "reload")]) == []
    assert confedit.permission_keys({}, {}, [("update",)]) == [("update",)]  # the whole object
