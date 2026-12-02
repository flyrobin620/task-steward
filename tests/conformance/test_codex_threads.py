"""``tsw.host.codex_threads`` against a stand-in ``codex app-server`` (T369 prototype, CX001 §4).

The stand-in answers the JSON-RPC requests the way codex-cli 0.163.0 did in the T369 probes and
logs each request, so the test reads what a real app-server would have been asked: the thread's
directory, sandbox and approval, the per-thread tsw MCP server registered with ``TSW_HOST=codex``,
the name, the turn, the lookup by name and the archive.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.support import REPO_ROOT, slack
from tsw.errors import ErrorCode, TswError
from tsw.host.codex_threads import CodexThreads, mcp_server_config

pytestmark = pytest.mark.use_case("UC-CODEX-001")

FAKE = REPO_ROOT / "tests" / "fixtures" / "fake_codex_app_server.py"


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    wrapper = tmp_path / "codex.cmd"
    wrapper.write_text(f'@"{sys.executable}" "{FAKE}" %*\r\n', encoding="utf-8")
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps(["worker T001 a1"]), encoding="utf-8")
    log = tmp_path / "codex.log"
    monkeypatch.setenv("FAKE_CODEX_ANSWERS", str(answers))
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    return wrapper, log


def requests(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]


def test_a_thread_is_started_named_driven_found_and_archived(
    fake: tuple[Path, Path], tmp_path: Path
) -> None:
    wrapper, log = fake
    home, workdir = tmp_path / "home", tmp_path / "home" / "work" / "T001" / "a1"
    mcp = mcp_server_config(home, python="py.exe", env={"PYTHONPATH": "src"})
    with CodexThreads(str(wrapper)) as threads:
        thread = threads.start(
            name="t001-a1-g1",
            cwd=workdir,
            model="gpt-6-luna",
            writable_roots=[workdir],
            mcp=mcp,
        )
        turn = threads.send(thread, "call whoami", effort="low", timeout=slack(60))
        found = threads.find("t001-a1-g1")
        threads.archive(thread)

    assert (turn.status, turn.final, turn.thread_id) == ("completed", "worker T001 a1", thread)
    assert found == [{"id": thread, "name": "t001-a1-g1", "cwd": None, "source": "vscode"}]
    sent: dict[str, Any] = {r["method"]: r.get("params") or {} for r in requests(log) if "id" in r}
    assert sent["initialize"]["clientInfo"]["name"] == "tsw_codex_threads"
    start = sent["thread/start"]
    assert (start["cwd"], start["sandbox"], start["approvalPolicy"], start["model"]) == (
        str(workdir),
        "workspace-write",
        "never",
        "gpt-6-luna",
    )
    assert start["config"]["sandbox_workspace_write"] == {"writable_roots": [str(workdir)]}
    server = start["config"]["mcp_servers"]["tsw"]
    assert server == {
        "command": "py.exe",
        "args": ["-X", "utf8", "-m", "tsw", "--home", str(home), "mcp"],
        "env": {"PYTHONPATH": "src", "TSW_HOST": "codex"},
        "default_tools_approval_mode": "approve",
    }
    assert sent["thread/name/set"] == {"threadId": thread, "name": "t001-a1-g1"}
    assert sent["turn/start"]["effort"] == "low"
    assert sent["thread/archive"] == {"threadId": thread}


def test_the_tsw_server_entry_can_leave_approval_to_the_user(tmp_path: Path) -> None:
    entry = mcp_server_config(tmp_path, python="py.exe", approve=False)
    assert "default_tools_approval_mode" not in entry
    assert entry["env"] == {"TSW_HOST": "codex"}


def test_a_thread_that_could_not_be_named_is_reported_with_its_id(
    fake: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before its first turn an unnamed thread cannot be found again (CX001 §9 G5): the id must
    reach the caller so it can be recorded or archived."""
    wrapper, _ = fake
    monkeypatch.setenv("FAKE_CODEX_FAIL_NAME", "1")
    with CodexThreads(str(wrapper)) as threads, pytest.raises(TswError) as raised:
        threads.start(name="t001-a1-g1", cwd=tmp_path, model="gpt-6-luna")
    assert raised.value.code is ErrorCode.UNKNOWN
    assert raised.value.details["reason"] == "thread_unnamed"
    assert raised.value.details["thread_id"] == "thread-1"


def test_a_turn_whose_notifications_come_before_its_response_is_read(
    fake: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Notifications that arrive before ``turn/start`` answers are not lost (PR #99 review)."""
    wrapper, _ = fake
    monkeypatch.setenv("FAKE_CODEX_EARLY", "1")
    with CodexThreads(str(wrapper)) as threads:
        thread = threads.start(name="t001-a1-g1", cwd=tmp_path, model="gpt-6-luna")
        turn = threads.send(thread, "call whoami", timeout=slack(10))
    assert (turn.status, turn.final) == ("completed", "worker T001 a1")
    assert turn.items == [{"type": "agentMessage"}]


def test_a_late_item_of_an_earlier_turn_is_not_this_turns(
    fake: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parked item with another turn's id stays out of this turn's result (T369 review r9)."""
    wrapper, _ = fake
    monkeypatch.setenv("FAKE_CODEX_EARLY", "1")
    monkeypatch.setenv("FAKE_CODEX_STALE", "1")
    with CodexThreads(str(wrapper)) as threads:
        thread = threads.start(name="t001-a1-g1", cwd=tmp_path, model="gpt-6-luna")
        turn = threads.send(thread, "call whoami", timeout=slack(10))
    assert (turn.status, turn.final) == ("completed", "worker T001 a1")
    assert turn.items == [{"type": "agentMessage"}]


def test_find_wants_the_exact_name(fake: tuple[Path, Path], tmp_path: Path) -> None:
    """``searchTerm`` matches any title containing the name; a generation's name is unique only
    within one data directory (T369 live K3: another data directory's ``t001-a1-g1 · …``)."""
    wrapper, _ = fake
    with CodexThreads(str(wrapper)) as threads:
        mine = threads.start(name="t001-a1-g1", cwd=tmp_path, model="gpt-6-luna")
        threads.start(name="t001-a1-g1 · T001 POC worker", cwd=tmp_path, model="gpt-6-luna")
        found = threads.find("t001-a1-g1")
        outside = threads.find("t001-a1-g1", under=tmp_path / "elsewhere")
    assert [f["id"] for f in found] == [mine]
    assert outside == []  # the stand-in records no folder: nothing is inside another one
