"""Shared fixtures and the result recorder used by ``tools/gate.py``.

Every test runs with its own data directory and a scrubbed environment: no inherited
``CLAUDE*`` / ``ANTHROPIC*`` / ``CODEX*`` variables nor git settings passed in ``GIT_CONFIG_*``,
and ``HOME`` / ``USERPROFILE`` /
``CLAUDE_CONFIG_DIR`` / ``CODEX_HOME`` / ``TSW_STATE_DIR`` / ``LOCALAPPDATA`` / ``ProgramFiles``
point into the test's temporary directory; ``schtasks`` is the stand-in
``tests/fixtures/fake_schtasks.py`` and the user ``Path`` the JSON file ``TSW_REG`` names. tsw looks
for a data directory that claims the current directory before ``TSW_HOME``
(``tsw.home.claiming_home``), so the tests refuse to run from a checkout inside one: they and
the processes they start would use that data directory.

Test processes do not flush to the disk (``_without_disk_flushes``): see that function.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tsw.home import Home, claiming_home, init_home
from tsw.ledger import Ledger

SCRUBBED_PREFIXES = ("CLAUDE", "ANTHROPIC", "CODEX", "COPILOT")
RESULTS_ENV = "TSW_RESULTS_FILE"
TIERS = ("unit", "component", "surface", "conformance")
FAKE_SCHTASKS = Path(__file__).resolve().parent / "fixtures" / "fake_schtasks.py"
FAKE_MODEL_LISTS = Path(__file__).resolve().parent / "fixtures" / "fake_model_lists.py"


@functools.lru_cache(maxsize=8)
def without_workdeck(path: str) -> str:
    """``path`` without the folders that hold a real ``workdeck`` or Copilot ``github`` app CLI.

    Cached per ``PATH`` value: the autouse fixture calls it for every test, and checking every
    folder of a long ``PATH`` each time costs hundreds of file lookups per test (T317).
    """
    names = (
        "workdeck",
        "workdeck.cmd",
        "workdeck.exe",
        "workdeck.ps1",
        "github",
        "github.exe",
        "github.cmd",
    )
    kept = [
        folder
        for folder in path.split(os.pathsep)
        if not (folder and any((Path(folder) / name).is_file() for name in names))
    ]
    return os.pathsep.join(kept)


@pytest.fixture(scope="session")
def reviewer_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """``codex`` and ``copilot`` stand-ins that answer the model lists (DN041,
    ``tests/fixtures/fake_model_lists.py``): first on every test's ``PATH``, so listing a
    reviewer's models never starts the real command lines (or reads the user's own login)."""
    folder = tmp_path_factory.mktemp("reviewer-bin")
    for name in ("codex", "copilot"):
        (folder / f"{name}.cmd").write_text(
            f'@"{sys.executable}" "{FAKE_MODEL_LISTS}" %*\r\n', encoding="utf-8"
        )
    return folder


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reviewer_bin: Path) -> Path:
    for key in list(os.environ):
        if key.upper().startswith(SCRUBBED_PREFIXES) or key in ("TSW_TEST_FAULTS", "TSW_REPO"):
            monkeypatch.delenv(key, raising=False)
        # Git settings a host passes in the environment (Claude Code sets safe.bareRepository,
        # credential helpers and core.fsmonitor this way, T398): the tests' git repositories, bare
        # origins included, behave as on a machine without them, as in CI.
        if key.upper().startswith("GIT_CONFIG_"):
            monkeypatch.delenv(key, raising=False)
    user = tmp_path / "user"
    user.mkdir()
    for key in ("HOME", "USERPROFILE", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.setenv(key, str(user))
    data_home = tmp_path / "tsw-home"
    monkeypatch.setenv("TSW_HOME", str(data_home))
    # Per-user state (the Dashboard token) and Task Scheduler stay inside the test (T283).
    monkeypatch.setenv("TSW_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("TSW_SCHTASKS", str(FAKE_SCHTASKS))
    monkeypatch.setenv("TSW_DASHBOARD_WAIT_SECONDS", "0.5")
    # The process table is a stand-in with no processes (T398): a Dashboard service a test starts
    # never watches the real Claude app, whose closing would update the test's checkout.
    monkeypatch.setenv("TSW_PROCESSES", str(tmp_path / "state" / "processes.json"))
    # No main session a test runs checks the real product repository for a new version (T400);
    # the tests of the check remove this.
    monkeypatch.setenv("TSW_UPDATE_CHECK", "off")
    # Never invoke the machine's real GitHub Copilot app CLI during tests (CP012 §2.4).
    monkeypatch.setenv("TSW_COPILOT_GITHUB", "off")
    # The install script's user Path is a JSON file standing in for HKCU\Environment, and the
    # per-user program folders are the test's (T308): no test reads or writes the real ones.
    monkeypatch.setenv("TSW_REG", str(tmp_path / "state" / "fake-reg.json"))
    for key in ("LOCALAPPDATA", "ProgramFiles"):
        monkeypatch.setenv(key, str(tmp_path / key.lower()))
    # The real workdeck stays out of reach (T309): a test that needs one puts the stand-in
    # tests/fixtures/fake_workdeck.py on PATH itself.
    path = without_workdeck(os.environ.get("PATH", ""))
    monkeypatch.setenv("PATH", os.pathsep.join([str(reviewer_bin), path]))
    return data_home


# ---------------------------------------------------------------------- output trace

TRACE_ENV = "TSW_TEST_TRACE"


@pytest.fixture(autouse=True)
def output_trace(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Any:
    """With ``TSW_TEST_TRACE=<folder>``, write every hook output, machine tool result and MCP
    result a test sees (in process) to ``<folder>/<test>.json``, the test's paths replaced by
    placeholders. Two runs, before and after a change to the core, are compared to show that
    the Claude Code host's outputs did not change (DN049 §4 items 2 and 3, T405). Off by
    default: nothing is patched."""
    folder = os.environ.get(TRACE_ENV)
    if not folder:
        yield None
        return
    from tests.claude_golden import REPO, normalizer  # noqa: PLC0415
    from tests.machine_harness import ORCH, Harness  # noqa: PLC0415
    from tsw.host.mcp import Server  # noqa: PLC0415
    from tsw.hosts.claude_code.hooks import Guard  # noqa: PLC0415
    from tsw.machine.base import Caller  # noqa: PLC0415

    norm = normalizer((tmp_path, "<TMP>"), (REPO, "<REPO>"), (Path(sys.executable), "<PY>"))
    entries: list[Any] = []

    def keep(kind: str, name: str, inp: Any, out: Any) -> None:
        text = json.dumps(
            {"kind": kind, "name": name, "in": inp, "out": out},
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        entries.append(json.loads(norm(text)))

    guard_run = Guard.run

    def traced_guard(self: Any, event: str) -> Any:
        try:
            out = guard_run(self, event)
        except Exception as exc:
            keep("hook", event, self.payload, {"raised": type(exc).__name__})
            raise
        keep("hook", event, self.payload, out)
        return out

    harness_run = Harness.run

    def traced_tool(self: Any, name: str, caller: Caller = ORCH, /, **inp: Any) -> Any:
        try:
            out = harness_run(self, name, caller, **inp)
        except Exception as exc:
            keep("tool", name, inp, {"raised": type(exc).__name__, "text": str(exc)})
            raise
        keep("tool", name, inp, out)
        return out

    tool_result = Server._tool_result  # pyright: ignore[reportPrivateUsage]

    def traced_mcp(self: Any, name: str, arguments: Any, meta: Any = None) -> Any:
        out = tool_result(self, name, arguments, meta)
        keep("mcp", name, arguments, out)
        return out

    server_tools = Server.tools

    def traced_list(self: Any, who: Any) -> Any:
        out = server_tools(self, who)
        keep("tools/list", who.role, None, out)
        return out

    monkeypatch.setattr(Guard, "run", traced_guard)
    monkeypatch.setattr(Harness, "run", traced_tool)
    monkeypatch.setattr(Server, "_tool_result", traced_mcp)
    monkeypatch.setattr(Server, "tools", traced_list)
    yield entries
    if entries:
        name = "".join(c if c.isalnum() or c in "-_." else "_" for c in request.node.nodeid)
        target = Path(folder) / f"{name[-180:]}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(entries, ensure_ascii=False, indent=1), encoding="utf-8")


@pytest.fixture(autouse=True)
def host_words(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host a process adopts for its words (``tsw.plugins.words.adopt``: the MCP server, the
    install) is the test's own: one test's host never reaches the next test in the process."""
    from tsw.plugins import words  # noqa: PLC0415

    monkeypatch.setattr(words, "_PROCESS", [])


@pytest.fixture
def home(isolated_env: Path, tmp_path: Path) -> Home:
    assert isolated_env.is_relative_to(tmp_path), "TSW_HOME must stay inside the test directory"
    created, _ = init_home(isolated_env)
    return created


@pytest.fixture
def ledger(home: Home) -> Ledger:
    return Ledger(home)


# ---------------------------------------------------------------------- result recorder


class _Recorder:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.started = time.time()
        self.collected = 0
        self.tests: dict[str, dict[str, Any]] = {}

    def item_meta(self, item: pytest.Item) -> dict[str, Any]:
        parts = Path(str(item.path)).parts
        tier = next((part for part in reversed(parts) if part in TIERS), "unknown")
        return {
            "nodeid": item.nodeid,
            "tier": tier,
            "use_cases": [str(m.args[0]) for m in item.iter_markers("use_case")],
            "transitions": [str(m.args[0]) for m in item.iter_markers("transition")],
            "outcome": "not_run",
        }


_RECORDER_KEY = pytest.StashKey[_Recorder]()

# ---------------------------------------------------------------------- disk flushes

_SQLITE_CONNECT = sqlite3.connect
_NO_FLUSHES = pytest.MonkeyPatch()


def _no_fsync(fd: int) -> None:
    del fd


def _connect_without_sync(*args: Any, **kwargs: Any) -> sqlite3.Connection:
    conn = _SQLITE_CONNECT(*args, **kwargs)
    # A file that is not a database, or is read-only or locked, fails here as it would on the
    # first statement; that statement still fails the same way, so the error is left to it.
    with contextlib.suppress(sqlite3.Error):
        conn.execute("PRAGMA synchronous = OFF")
    return conn


def _without_disk_flushes() -> None:
    """Turn off flushes to the disk in this test process (T317).

    tsw flushes every ledger append, derived file and SQLite commit (``os.fsync``, SQLite
    ``synchronous``). Several test processes flushing at once on a CI runner wait on the disk:
    four parallel shards made each flush about 30 times slower and the component tier 5 to 10
    times slower. A flush only matters when the machine loses power, which no test does, so the
    tests replace this part of the platform; every tsw code path still runs, writes and replaces
    files and commits transactions as before. Processes the tests start (``tsw``, MCP servers,
    hooks) keep flushing.
    """
    _NO_FLUSHES.setattr(os, "fsync", _no_fsync)
    _NO_FLUSHES.setattr(sqlite3, "connect", _connect_without_sync)


def pytest_unconfigure(config: pytest.Config) -> None:
    del config
    _NO_FLUSHES.undo()


def pytest_configure(config: pytest.Config) -> None:
    _without_disk_flushes()
    target = os.environ.get(RESULTS_ENV)
    if target:
        config.stash[_RECORDER_KEY] = _Recorder(Path(target))


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    recorder = config.stash.get(_RECORDER_KEY, None)
    if recorder is None:
        return
    recorder.collected = len(items)
    for item in items:
        recorder.tests[item.nodeid] = recorder.item_meta(item)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    config = _CONFIG.get("config")
    if config is None:
        return
    recorder = config.stash.get(_RECORDER_KEY, None)
    if recorder is None or report.nodeid not in recorder.tests:
        return
    entry = recorder.tests[report.nodeid]
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        entry["outcome"] = report.outcome
    elif report.when == "teardown" and report.outcome == "failed":
        entry["outcome"] = "failed"


_CONFIG: dict[str, pytest.Config] = {}


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session: pytest.Session) -> None:
    _CONFIG["config"] = session.config
    claimed = claiming_home(Path.cwd().resolve())
    if claimed is not None:
        pytest.exit(
            f"测试在声明了 claim_sessions 的数据目录 {claimed} 之中运行，会读写它；"
            "换到该目录之外的检出再运行",
            returncode=4,
        )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    recorder = session.config.stash.get(_RECORDER_KEY, None)
    if recorder is None:
        return
    recorder.path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "started": recorder.started,
        "finished": time.time(),
        "exitstatus": int(exitstatus),
        "collected": recorder.collected,
        "tests": list(recorder.tests.values()),
    }
    recorder.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
