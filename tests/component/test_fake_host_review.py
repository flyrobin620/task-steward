"""More of the core's extension points with the fake host (``tests/fixtures/fake_host``): what
the first review round of T405 found missing (DN049 §3.2–§3.4, §3.9)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.component.test_fake_host import (
    checkout,
    fake_harness,
    host_worktree,
    start,
)
from tests.machine_harness import MACHINE, Harness
from tsw import lease
from tsw.errors import TswError
from tsw.home import Home
from tsw.host.guard import run_hook
from tsw.host.identity import SESSION_ENV, resolve
from tsw.host.mcp import Server
from tsw.plugins import registry

pytestmark = pytest.mark.use_case("UC-HOST-015")
FAKE = "tests.fixtures.fake_host"
LAUNCHER = Path(__file__).resolve().parents[2] / "plugin" / "bin" / "tsw_launch.py"


@pytest.fixture(autouse=True)
def fake_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TSW_PLUGINS", FAKE)
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)


def adopted(h: Harness, repo: Path, tmp_path: Path, task_id: str = "T001") -> Path:
    data = start(h, task_id)["events"][0]["data"]
    made = host_worktree(repo, tmp_path / f"wt-{task_id}", f"app/{task_id.lower()}")
    h.run(
        "attempt_reconcile",
        task_id=task_id,
        attempt=data["attempt"],
        generation=data["generation"],
        outcome="created",
        session_ref=f"fake-{task_id}",
        brief_delivered=True,
        worktree={"path": str(made)},
    )
    return made


def test_the_hosts_own_check_of_the_receipt_comes_first(home: Home, tmp_path: Path) -> None:
    repo = checkout(tmp_path)
    h = fake_harness(home, repo)
    registry.host("fake-host").render_instructions(home)
    data = start(h, "T001")["events"][0]["data"]
    made = host_worktree(repo, tmp_path / "wt", "not-ours")
    with pytest.raises(TswError) as refused:
        h.run(
            "attempt_reconcile",
            task_id="T001",
            attempt=data["attempt"],
            generation=data["generation"],
            outcome="created",
            session_ref="fake-w1",
            brief_delivered=True,
            worktree={"path": str(made), "branch": "not-ours"},
        )
    assert refused.value.details["reason"] == "worktree_rejected"
    assert refused.value.details["problems"] == ["fake-app 不会建这个分支"]


def test_a_patch_that_writes_several_files_is_checked_file_by_file(
    home: Home, tmp_path: Path
) -> None:
    repo = checkout(tmp_path)
    h = fake_harness(home, repo)
    registry.host("fake-host").render_instructions(home)
    made = adopted(h, repo, tmp_path)

    def patch(*paths: Path) -> dict[str, Any]:
        payload = {
            "sessionId": "fake-T001",
            "cwd": str(made),
            "toolName": "apply_patch",
            "toolArgs": {"paths": [str(p) for p in paths]},
        }
        out = run_hook("preToolUse", home, {}, json.dumps(payload), host="fake-host").stdout
        found: dict[str, Any] = json.loads(out)
        return found

    assert patch(made / "a.py", made / "b.py") == {}
    # Outside the data directory every file is the host's and the user's (decision 0008).
    assert patch(made / "a.py", tmp_path / "outside.py") == {}
    assert patch(made / "a.py", home.root / "ledger" / "x")["permissionDecision"] == "deny"


def test_a_session_named_in_the_mcp_environment_is_resolved_from_it(home: Home) -> None:
    h = fake_harness(home, None)
    registry.host("fake-host").render_instructions(home)
    h.register("T001")
    h.plan("T001")
    started = h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)
    binding = started["events"][0]["data"]["binding"]
    # The host starts the session's MCP server with its session in the environment; no _meta.
    server = Server(home, {"TSW_HOST": "fake", "FAKE_SESSION_ID": "fake-w5"}, home.root)
    server.machine = MACHINE
    assert server.call("whoami", {"binding": binding})["pending_role"] == "worker"
    listed = {t["name"] for t in server.tools(server.listed_identity())}
    assert "submit" in listed and "task_dispatch" not in listed  # the worker's, not the main's


def test_the_session_start_hook_ties_a_session_by_the_mark_in_its_first_prompt(
    home: Home,
) -> None:
    h = fake_harness(home, None)
    registry.host("fake-host").render_instructions(home)
    h.register("T001")
    h.plan("T001")
    started = h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)
    payload = {"sessionId": "fake-w6", "cwd": str(home.root), "prompt": started["prompt"]}
    out = run_hook("sessionStart", home, {}, json.dumps(payload), host="fake-host").stdout
    context = json.loads(out)["additionalContext"]
    assert "正在为 TaskSteward 任务 T001" in context and "主会话（数据目录" not in context
    with h.ledger.view() as conn:
        assert lease.orchestrator_session(conn) == "orch-1"  # the new session took no lease
        who = resolve(conn, home, {SESSION_ENV: "fake-w6"}, home.root)
    assert who.pending and who.pending_role == "worker"


def test_the_command_line_knows_a_session_the_host_names_in_its_environment(
    home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tsw import cli  # noqa: PLC0415

    repo = checkout(tmp_path)
    h = fake_harness(home, repo)
    registry.host("fake-host").render_instructions(home)
    made = adopted(h, repo, tmp_path)
    # A session's shell has only the host's own variable, no TSW_HOST (that is the MCP's).
    monkeypatch.delenv("TSW_HOST", raising=False)
    monkeypatch.setenv("FAKE_SESSION_ID", "fake-T001")
    monkeypatch.chdir(made)
    # A worker may not run tsw commands that act for the caller; it uses the MCP tools.
    assert cli.main(["task", "list"]) == 3
    assert cli.main(["home"]) == 0  # read-only commands every session may run


def test_the_brief_says_the_host_makes_the_worktree_and_lists_its_skills(
    home: Home, tmp_path: Path
) -> None:
    repo = checkout(tmp_path)
    h = fake_harness(home, repo)
    registry.host("fake-host").render_instructions(home)
    start(h, "T001")
    brief = (home.root / "runs" / "T001" / "a1" / "brief.md").read_text(encoding="utf-8")
    assert "宿主为本会话新建的仓库 demo 的 git worktree" in brief
    assert "基线 `origin/main`" in brief
    assert ".fake/skills/" in brief and "gh-account" in brief


def test_the_fallback_is_printed_for_a_host_this_runtime_does_not_know(tmp_path: Path) -> None:
    command = [sys.executable, "-X", "utf8", str(LAUNCHER), "guard", "PreToolUse"]
    command += ["--host", "a-host-from-the-future", "--fallback", '{"ok": true}']
    command += ["--home", str(tmp_path / "nowhere")]
    result = subprocess.run(
        command, input="{}", capture_output=True, text=True, encoding="utf-8", check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == '{"ok": true}'


def lose(h: Harness, task_id: str, attempt: str) -> None:
    """T15: the session is gone; the attempt is replaced and the task is ready again."""
    h.run("attempt_update", task_id=task_id, attempt=attempt, event="lost", evidence="不存在")


def test_a_takeover_needs_the_earlier_worktree_clean_and_still_there(
    home: Home, tmp_path: Path
) -> None:
    """DN049 §3.2 item 4 (review r2 F9): uncommitted work in the earlier attempt's worktree
    refuses the next start; a worktree the host deleted is no takeover at all."""
    repo = checkout(tmp_path)
    h = fake_harness(home, repo)
    registry.host("fake-host").render_instructions(home)
    made = adopted(h, repo, tmp_path)
    (made / "draft.txt").write_text("work\n", encoding="utf-8")
    lose(h, "T001", "a1")
    with pytest.raises(TswError) as dirty:
        h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)
    assert dirty.value.details["reason"] == "takeover_uncommitted"
    subprocess.run(["git", "-C", str(made), "add", "draft.txt"], check=True)
    subprocess.run(
        ["git", "-C", str(made), "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "w"],
        check=True,
    )
    taken = h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)
    assert taken["create"]["takes_over"] == "a1" and taken["create"]["base"] == "app/t001"
    brief = (home.root / "runs" / "T001" / "a2" / "brief.md").read_text(encoding="utf-8")
    assert "本 attempt 接手 a1" in brief and taken["create"]["base_commit"] in brief


def test_a_worktree_the_host_deleted_is_not_taken_over(home: Home, tmp_path: Path) -> None:
    repo = checkout(tmp_path)
    h = fake_harness(home, repo)
    registry.host("fake-host").render_instructions(home)
    made = adopted(h, repo, tmp_path)
    (made / "draft.txt").write_text("lost with the folder\n", encoding="utf-8")
    lose(h, "T001", "a1")
    # The host archived the session: its folder is gone, the branch stays.
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "remove", "--force", str(made)],
        check=True,
        capture_output=True,
    )
    started = h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)
    assert "takes_over" not in started["create"] and started["create"]["base"] == "origin/main"
