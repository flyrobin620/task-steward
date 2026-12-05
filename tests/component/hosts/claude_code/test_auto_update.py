"""The update on closing Claude app: the watcher on real git, files and the Dashboard app (DN033,
CC033; T398).

The process table is the ``TSW_PROCESSES`` stand-in and Task Scheduler the ``TSW_SCHTASKS``
stand-in (simulated); git (a bare ``origin`` and a checkout), ``tsw-home.json`` and the Dashboard
app are real. Runs that reach the update itself, in child processes on a copy of the product, are
in ``tests/surface/test_auto_update_surface.py``.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

import pytest

from tests.component.test_terminal_update import Remote, _git
from tests.support import slack
from tsw.config import CONFIG_FILE
from tsw.home import Home, read_marker, record_auto_update
from tsw.host import auto_update as au
from tsw.host import dashboard_service as ds
from tsw.host import workdeck_sync
from tsw.host.status_app import StatusApp, make_server
from tsw.locks import FileLock

UC = "UC-HOST-013"
APP = r"C:\Programs\AnthropicClaude\app-18.1\claude.exe"


def table(env: dict[str, str], *rows: dict[str, Any]) -> None:
    """What the process-table stand-in reports from now on."""
    path = Path(env[au.processes.PROCESSES_ENV])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"processes": list(rows)}), encoding="utf-8")


def app_main(pid: int = 100) -> dict[str, Any]:
    return {"pid": pid, "image": APP, "command": f'"{APP}"', "started": time.time()}


def mcp(pid: int = 200, started: float | None = None) -> dict[str, Any]:
    return {
        "pid": pid,
        "image": r"C:\Python\python.exe",
        "command": "python -X utf8 -u C:/c/plugins/cache/t/t/abc/bin/tsw_launch.py mcp",
        "started": started if started is not None else time.time(),
    }


def config(home: Home, **update: Any) -> None:
    path = home.path(CONFIG_FILE)
    data: dict[str, Any] = (
        json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"version": 1}
    )
    data.setdefault("update", {}).update(update)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def last(home: Home) -> dict[str, Any] | None:
    """The recorded outcome. A test polling it while the watcher's thread replaces the file can
    meet the moment Windows refuses to open a file being replaced: read again."""
    for _ in range(100):
        try:
            return read_marker(home.root).get("auto_update")
        except PermissionError:
            time.sleep(0.02)
    return read_marker(home.root).get("auto_update")


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    found = dict(os.environ)
    found[au.POLL_ENV] = "0.05"
    found[au.SESSION_WAIT_ENV] = "0.2"
    table(found)
    return found


@pytest.fixture
def remote(tmp_path: Path) -> Remote:
    return Remote(tmp_path)


@pytest.fixture
def watcher(home: Home, env: dict[str, str], remote: Remote) -> au.Watcher:
    code, output = ds._register(home, env, ds.home_key(home))  # pyright: ignore[reportPrivateUsage]
    assert code == 0, output
    lines: list[str] = []
    found = au.Watcher(home, env, repo=remote.checkout, log=lines.append)
    found.lines = lines  # type: ignore[attr-defined]
    return found


@pytest.mark.use_case(UC)
def test_nothing_new_records_nothing(watcher: au.Watcher, home: Home) -> None:
    assert watcher.after_close() is False
    assert last(home) is None


# The repetition T398 first registered: on the logon trigger, where Task Scheduler starts it only
# at a logon (a task registered after the logon never repeated, T398 live).
LOGON_REPETITION = (
    "<LogonTrigger>\n      <Repetition>\n        <Interval>PT1M</Interval>\n      </Repetition>"
)


def _stale_task(home: Home, env: dict[str, str], *, form: str = "none") -> None:
    """The registered task as an older tsw registered it: no time trigger (``none``, before
    T398), the logon trigger's repetition (``logon``, T398's first version), or a time trigger
    whose start names no zone (``zoneless``: read in the system's zone, T398 live)."""
    path = Path(env["TSW_STATE_DIR"]) / "fake-schtasks.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    name = ds.task_name(ds.home_key(home))
    xml = data["tasks"][name]["xml"]
    if form == "zoneless":
        xml = xml.replace("Z</StartBoundary>", "</StartBoundary>", 1)
    else:
        start = xml.index("    <TimeTrigger>")
        end = xml.index("</TimeTrigger>") + len("</TimeTrigger>\n")
        xml = xml[:start] + xml[end:]
    if form == "logon":
        xml = xml.replace("<LogonTrigger>", LOGON_REPETITION, 1)
    data["tasks"][name]["xml"] = xml
    path.write_text(json.dumps(data), encoding="utf-8")


def _unregistered(home: Home, env: dict[str, str]) -> None:
    ds.schtasks(env, "/Delete", "/TN", ds.task_name(ds.home_key(home)), "/F")


def _session_left(home: Home, env: dict[str, str], remote: Remote) -> None:
    table(env, mcp())


def _app_reopened(home: Home, env: dict[str, str], remote: Remote) -> None:
    table(env, app_main())


def _gate_running(home: Home, env: dict[str, str], remote: Remote) -> None:
    gate = {
        "pid": 300,
        "image": r"C:\Python\python.exe",
        "command": "python -X utf8 tools/gate.py",
        "started": 1.0,
    }
    table(env, gate)


def _local_change(home: Home, env: dict[str, str], remote: Remote) -> None:
    (remote.checkout / "tsw" / "ledger.py").write_text("y\n", encoding="utf-8")


def _other_branch(home: Home, env: dict[str, str], remote: Remote) -> None:
    _git(remote.checkout, "checkout", "-q", "-b", "dev")


def _stale(home: Home, env: dict[str, str], remote: Remote) -> None:
    _stale_task(home, env)


def _no_task(home: Home, env: dict[str, str], remote: Remote) -> None:
    _unregistered(home, env)


@pytest.mark.use_case(UC)
@pytest.mark.parametrize(
    ("arrange", "reason"),
    [
        (_session_left, "会话进程（tsw MCP）在等待时间内没有结束"),
        (_app_reopened, "Claude app 已经重新打开"),
        (_gate_running, "还有 worker 的进程在运行（300 python -X utf8 tools/gate.py）"),
        (_local_change, "产品检出有本地改动"),
        (_other_branch, "不在 main 分支（dev）"),
        (_stale, "计划任务需要重新登记"),
        (_no_task, "没有找到 Dashboard 服务的计划任务"),
    ],
)
def test_what_stands_in_the_way_skips_and_is_recorded(
    watcher: au.Watcher,
    remote: Remote,
    arrange: Callable[[Home, dict[str, str], Remote], None],
    reason: str,
) -> None:
    home, env = watcher.home, dict(watcher.env)
    before = remote.head()
    target = remote.push({"tsw/ledger.py": "x = 2\n"}, "T900 change")
    arrange(home, env, remote)
    assert watcher.after_close() is False
    found = last(home)
    assert found is not None and found["outcome"] == "skipped", found
    assert reason in found["reason"]
    assert (found["from"], found["to"], found["announced_at"]) == (before, target, None)
    assert remote.head() == before  # nothing changed


@pytest.mark.use_case(UC)
def test_a_fetch_that_fails_is_a_skip(watcher: au.Watcher, home: Home, remote: Remote) -> None:
    _git(remote.checkout, "config", "remote.origin.url", str(remote.checkout.parent / "gone.git"))
    _git(remote.checkout, "config", "--unset-all", f"url.{remote.bare.as_posix()}.insteadOf")
    assert watcher.after_close() is False
    found = last(home)
    assert found is not None and found["outcome"] == "skipped"
    assert "git fetch origin 失败" in found["reason"]


@pytest.mark.use_case(UC)
def test_the_watcher_waits_for_the_app_to_exit_then_acts(
    watcher: au.Watcher, home: Home, env: dict[str, str], remote: Remote
) -> None:
    remote.push({"tsw/ledger.py": "x = 2\n"}, "T900 change")
    (remote.checkout / "tsw" / "ledger.py").write_text("local\n", encoding="utf-8")  # a skip
    table(env, app_main())
    done: list[bool] = []
    thread = threading.Thread(target=lambda: done.append(watcher.run()), daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + slack(10)
        while not any("守候 Claude app" in line for line in watcher.lines):  # type: ignore[attr-defined]
            assert time.monotonic() < deadline, watcher.lines  # type: ignore[attr-defined]
            time.sleep(0.05)
        assert last(home) is None  # the app still runs: nothing yet
        table(env)  # the app exits
        while last(home) is None:
            assert time.monotonic() < deadline, watcher.lines  # type: ignore[attr-defined]
            time.sleep(0.05)
        found = last(home)
        assert found is not None and "产品检出有本地改动" in found["reason"]
    finally:
        watcher.stop.set()
        thread.join(slack(10))
    assert done == [False]  # a skip does not end the service


@pytest.mark.use_case(UC)
def test_turned_off_it_does_not_watch(
    watcher: au.Watcher, home: Home, env: dict[str, str], remote: Remote
) -> None:
    config(home, auto_on_app_close=False)
    remote.push({"tsw/ledger.py": "x = 2\n"}, "T900 change")
    (remote.checkout / "tsw" / "ledger.py").write_text("local\n", encoding="utf-8")
    table(env, app_main())
    thread = threading.Thread(target=watcher.run, daemon=True)
    thread.start()
    try:
        time.sleep(0.3)
        table(env)
        time.sleep(0.5)
        assert last(home) is None
        assert any("自动更新未开启" in line for line in watcher.lines)  # type: ignore[attr-defined]
    finally:
        watcher.stop.set()
        thread.join(slack(10))


@pytest.mark.use_case(UC)
def test_turned_off_while_the_app_runs_it_does_not_update_on_that_close(
    watcher: au.Watcher, home: Home, env: dict[str, str], remote: Remote
) -> None:
    """Review r1 F3: the switch is read again when the app exits."""
    remote.push({"tsw/ledger.py": "x = 2\n"}, "T900 change")
    (remote.checkout / "tsw" / "ledger.py").write_text("local\n", encoding="utf-8")
    table(env, app_main())
    thread = threading.Thread(target=watcher.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + slack(10)
        while not any("守候 Claude app" in line for line in watcher.lines):  # type: ignore[attr-defined]
            assert time.monotonic() < deadline, watcher.lines  # type: ignore[attr-defined]
            time.sleep(0.05)
        config(home, auto_on_app_close=False)
        table(env)  # the app exits
        while not any("自动更新已关闭" in line for line in watcher.lines):  # type: ignore[attr-defined]
            assert time.monotonic() < deadline, watcher.lines  # type: ignore[attr-defined]
            time.sleep(0.05)
        assert last(home) is None
    finally:
        watcher.stop.set()
        thread.join(slack(10))


@pytest.mark.use_case(UC)
def test_a_marker_for_a_run_that_changed_nothing_is_dropped(
    watcher: au.Watcher, home: Home, env: dict[str, str], remote: Remote
) -> None:
    marker = au.marker_path(env, ds.home_key(home))
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"from": remote.head(), "to": "x"}), encoding="utf-8")
    assert watcher.resume() is False
    assert not marker.exists() and last(home) is None


@pytest.mark.use_case(UC)
@pytest.mark.parametrize(
    ("outcome", "words"),
    [
        ("updated", ["已自动更新 tsw", "账本序号 7", "render 失败", "update_record"]),
        ("rolled_back", ["失败：render 失败", "已退回原来的版本", "tsw host update"]),
        ("rollback_failed", ["没有能退回", "tsw host update"]),
        ("skipped", ["自动更新跳过了：render 失败", "再关闭一次 Claude app"]),
    ],
)
def test_the_main_session_is_told_once(home: Home, outcome: str, words: list[str]) -> None:
    record_auto_update(
        home,
        {
            "at": "t",
            "outcome": outcome,
            "from": "a" * 40,
            "to": "b" * 40,
            "reason": "render 失败",
            "sequence": 7,
            "announced_at": None,
        },
    )
    told = au.notice(home)
    assert told is not None and "aaaaaaaaaaaa → bbbbbbbbbbbb" in told
    for word in words:
        assert word in told
    assert au.notice(home) is None
    found = last(home)
    assert found is not None and found["announced_at"]


@pytest.mark.use_case(UC)
@pytest.mark.use_case("UC-DIRECT-006")
@pytest.mark.parametrize("form", ["none", "logon", "zoneless"])
def test_a_restart_registers_a_stale_task_again(home: Home, env: dict[str, str], form: str) -> None:
    key = ds.home_key(home)
    ds._register(home, env, key)  # pyright: ignore[reportPrivateUsage]
    _stale_task(home, env, form=form)
    assert ds.task_current(env, key) is False
    assert ds.status(home, env, 47801)["task_current"] is False
    result = ds.restart(home, env, 47801)
    assert result["reregistered"] is True
    assert ds.task_current(env, key) is True
    again = ds.restart(home, env, 47801)
    assert "reregistered" not in again
    _unregistered(home, env)
    assert ds.task_current(env, key) is None


@pytest.fixture
def hosted(home: Home) -> Iterator[StatusApp]:
    env = dict(os.environ)
    key = ds.home_key(home)
    ds.ensure_store(env, key, home)
    app = StatusApp(home, verify=ds.verifier(env, key), cookie_max_age=ds.COOKIE_MAX_AGE)
    app.token = ds.issue_token(env, key)
    server = make_server(app, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield app
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.use_case(UC)
def test_the_dashboard_refuses_writes_while_updating(hosted: StatusApp) -> None:
    def post() -> tuple[int, dict[str, Any]]:
        conn = HTTPConnection("127.0.0.1", hosted.port, timeout=slack(5))
        conn.request(
            "POST",
            "/api/tasks/T999/accept",
            body="{}",
            headers={
                "Cookie": f"tsw_token={hosted.token}",
                "Origin": f"http://127.0.0.1:{hosted.port}",
                "X-TSW-Token": hosted.token,
                "Content-Type": "application/json",
            },
        )
        response = conn.getresponse()
        body = json.loads(response.read().decode("utf-8") or "{}")
        conn.close()
        return response.status, body

    hosted.updating = "tsw 正在自动更新，请稍候再试"
    status, body = post()
    assert status == 503 and body["reason"] == "updating" and "自动更新" in body["message"]
    hosted.updating = None
    status, body = post()
    assert status != 503


HANGING = """\
import subprocess, sys, time
from pathlib import Path

here = Path(__file__).resolve().parent.parent
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
(here / "grandchild.pid").write_text(str(child.pid), encoding="utf-8")
print("started", flush=True)
time.sleep(120)
"""


@pytest.mark.use_case(UC)
def test_a_child_that_hangs_is_ended_with_the_processes_it_started(
    home: Home, env: dict[str, str], tmp_path: Path
) -> None:
    """Review r1 (Copilot): the pulled version runs in a process the child starts; a timeout
    ends both and does not wait on their output."""
    fake = tmp_path / "hanging"
    (fake / "tsw").mkdir(parents=True)
    (fake / "tsw" / "__init__.py").write_text("", encoding="utf-8")
    (fake / "tsw" / "__main__.py").write_text(HANGING, encoding="utf-8")
    env[au.CHILD_TIMEOUT_ENV] = "3"
    lines: list[str] = []
    watcher = au.Watcher(home, env, repo=fake, log=lines.append)
    began = time.monotonic()
    result, error = watcher._tsw("host", "update", "--auto", "--json")  # pyright: ignore[reportPrivateUsage]
    assert time.monotonic() - began < slack(60)
    assert result is None and error is not None and "超过 3 秒没有结束" in error["message"]
    grandchild = int((fake / "grandchild.pid").read_text(encoding="utf-8"))
    deadline = time.monotonic() + slack(10)
    real: dict[str, str] = {}  # the real process table, not the stand-in
    while au.processes.alive(real, [grandchild]):
        assert time.monotonic() < deadline, "the pulled version's process is still running"
        time.sleep(0.1)
    assert any("已结束它的进程树" in line for line in lines)


@pytest.mark.use_case(UC)
def test_a_rollback_does_not_move_the_checkout_under_another_update(
    watcher: au.Watcher, home: Home, env: dict[str, str], remote: Remote
) -> None:
    """Review r1 (Copilot): the terminal's update holds the lock; the checkout is its."""
    before = remote.head()
    target = remote.push({"tsw/ledger.py": "x = 2\n"}, "T900 change")
    _git(remote.checkout, "fetch", "-q", "origin")
    _git(remote.checkout, "merge", "-q", "--ff-only", "origin/main")
    lock = FileLock(au.update_lock_path(env, ds.home_key(home)), timeout=0)
    lock.acquire()
    try:
        watcher.rollback(before, target, "render 失败", [])
    finally:
        lock.release()
    found = last(home)
    assert found is not None and found["outcome"] == "rollback_failed"
    assert "另一个 tsw 更新正在进行" in found["reason"]
    assert remote.head() == target
    marker = json.loads(au.marker_path(env, ds.home_key(home)).read_text(encoding="utf-8"))
    # The phase is written before the reset is tried; update() and resume(), which call this,
    # drop the marker afterwards: a failed rollback is not tried again (DN033).
    assert marker["phase"] == "rollback"


@pytest.mark.use_case(UC)
def test_a_close_that_fails_does_not_end_the_watch(
    watcher: au.Watcher, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run through the watcher's own code that raises (the marker file locked past the wait,
    say) is logged, and the next close is still watched."""
    calls: list[int] = []

    def failing() -> bool:
        calls.append(1)
        raise PermissionError("tsw-home.json")

    monkeypatch.setattr(watcher, "after_close", failing)
    thread = threading.Thread(target=watcher.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + slack(10)
        lines: list[str] = watcher.lines  # type: ignore[attr-defined]
        for opened in (1, 2):
            table(env, app_main())
            while sum("守候 Claude app" in line for line in lines) < opened:
                assert time.monotonic() < deadline, lines
                time.sleep(0.05)
            table(env)  # the app exits
            while sum("继续守候" in line for line in lines) < opened:  # logged after the call
                assert time.monotonic() < deadline, lines
                time.sleep(0.05)
        assert sum("继续守候" in line for line in watcher.lines) == 2  # type: ignore[attr-defined]
        assert thread.is_alive()
    finally:
        watcher.stop.set()
        thread.join(slack(10))


@pytest.mark.use_case(UC)
def test_the_marker_is_read_and_replaced_while_another_process_has_it_open(home: Home) -> None:
    """Windows refuses both for a moment; tsw waits for that moment (the hook reads the file the
    service writes)."""
    holder = home.root / "tsw-home.json"
    stream = holder.open("rb")  # another reader, as the SessionStart hook
    released = threading.Timer(0.3, stream.close)
    released.start()
    try:
        record_auto_update(home, {"outcome": "skipped", "announced_at": None})
    finally:
        released.join()
    assert last(home) == {"outcome": "skipped", "announced_at": None}


@pytest.mark.use_case(UC)
def test_writers_and_readers_of_the_marker_at_once(home: Home) -> None:
    """Review r4 F8: the watcher's thread and commands read and replace tsw-home.json at once;
    each writer has a temporary file of its own and none is left behind."""
    errors: list[BaseException] = []

    def write(n: int) -> None:
        try:
            for i in range(20):
                record_auto_update(home, {"outcome": "skipped", "n": n, "i": i})
        except BaseException as exc:  # collected for the assertion
            errors.append(exc)

    def read() -> None:
        try:
            for _ in range(60):
                read_marker(home.root)
        except BaseException as exc:  # collected for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(3)]
    threads += [threading.Thread(target=read) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(slack(60))
    assert errors == []
    found = last(home)
    assert found is not None and found["i"] == 19
    assert sorted(p.name for p in home.root.glob("tsw-home.json.*")) == []


@pytest.mark.use_case(UC)
@pytest.mark.parametrize("form", ["none", "logon", "zoneless"])
def test_the_update_on_closing_the_app_registers_a_stale_task_without_ending_it(
    home: Home, env: dict[str, str], form: str
) -> None:
    """T398 live: the task T398 first registered repeated its logon trigger, which never ran, so
    the service did not start again. The update the old service runs registers the task again
    with the new code (no /End: that would end the update), and the time trigger then starts the
    service that ended."""
    key = ds.home_key(home)
    ds._register(home, env, key)  # pyright: ignore[reportPrivateUsage]
    _stale_task(home, env, form=form)
    calls = Path(env["TSW_STATE_DIR"]) / "fake-schtasks.json"
    before = len(json.loads(calls.read_text("utf-8"))["calls"])
    result = workdeck_sync.restart_deck(home, env)
    assert result["reregistered"] is True
    assert ds.task_current(env, key) is True
    verbs = [c[0] for c in json.loads(calls.read_text("utf-8"))["calls"][before:]]
    assert "/Create" in verbs and "/End" not in verbs and "/Run" not in verbs
    again = workdeck_sync.restart_deck(home, env)
    assert "reregistered" not in again
