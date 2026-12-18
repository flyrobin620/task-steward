"""The spare-session pool (DN038, T363) through the real tools, projection, hooks, MCP
server and Dashboard app.

The host's session registry and inboxes are fakes in the test's own ``CLAUDE_CONFIG_DIR``
(tests/fixtures/fake_inbox.py); git is real, in temporary repositories.
"""

from __future__ import annotations

import json
import shlex
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.component.hosts.claude_code import test_workdeck_source as wd
from tests.component.hosts.claude_code.test_workdeck_source import HUMAN, begin, injected, turn
from tests.component.test_workspace import checkout, git
from tests.fixtures.fake_inbox import FakeInbox
from tests.machine_harness import MACHINE, ORCH, Harness
from tsw import lease
from tsw.errors import TswError
from tsw.home import Home
from tsw.host import inbox as inbox_mod
from tsw.host.identity import SESSION_ENV, resolve
from tsw.host.mcp import Server
from tsw.host.new_task import tagged
from tsw.host.session_labels import all_labels
from tsw.host.status import render as status_render
from tsw.host.status_app import StatusApp
from tsw.hosts.claude_code import session_inbox
from tsw.hosts.claude_code.hooks import Guard
from tsw.machine import spares as spares_mod
from tsw.machine.base import Caller

POOL = "UC-SPARE-001"
TASK = "UC-SPARE-002"
CHAT = "UC-SPARE-003"
NEW_TASK = "UC-SPARE-004"
DASHBOARD_ORIGIN = {"kind": "peer", "from": "tsw-dashboard", "verifiedLocal": True}
# The Dashboard reads the real clock, the harness's is in the past: no spare is too old for it.
YOUNG = {"scheduling": {"spare": {"enabled": True, "count": 2, "max_age_hours": 1_000_000}}}


@pytest.fixture(autouse=True)
def same_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hooks run on the machine that holds the lease (the harness's)."""
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)


@pytest.fixture
def inboxes() -> Iterator[Callable[[str], FakeInbox]]:
    """Fake running sessions in the registry the host would publish (CC038)."""
    made: list[FakeInbox] = []

    def make(session: str) -> FakeInbox:
        found = FakeInbox(session_inbox.sessions_dir(), session, pid=5000 + len(made))
        made.append(found)
        return found

    yield make
    for found in made:
        found.close()


def reason_of(call: Callable[[], Any]) -> str:
    with pytest.raises(TswError) as exc:
        call()
    return str(exc.value.details.get("reason"))


def spare(h: Harness, session: str) -> str:
    """Make one spare session in the user's turn, as the orchestrator does."""
    out = h.run("spare_start", user_turn=True)
    sid = str(out["events"][0]["data"]["spare_id"])
    h.run("spare_reconcile", spare_id=sid, outcome="created", session_ref=session)
    return sid


def hook(h: Harness, session: str, event: str, cwd: Path, **fields: Any) -> Any:
    env = {SESSION_ENV: session}
    return Guard(h.home, env, {"cwd": str(cwd), "hook_event_name": event, **fields}).run(event)


def who(h: Harness, session: str, cwd: Path) -> Any:
    with h.ledger.view() as conn:
        return resolve(conn, h.home, {SESSION_ENV: session}, cwd)


def pool(h: Harness) -> dict[str, Any]:
    with h.ledger.view() as conn:
        found = inbox_mod.attention(conn, h.ledger.storage, h.config, None, h.clock.now)["spares"]
    return found[0] if found else {}


# ---------------------------------------------------------------------- the pool


@pytest.mark.use_case(POOL)
def test_spare_start_only_in_the_users_turn_and_up_to_the_target(home: Home) -> None:
    h = Harness(home)
    assert reason_of(lambda: h.run("spare_start", user_turn=False)) == "g_window"
    out = h.run("spare_start", user_turn=True)
    data = out["events"][0]["data"]
    assert data["spare_id"] == "S1" and data["workdir"] == "spares/S1"
    assert out["session_name"] == "spare-s1" and out["title"] == "[备用] S1"
    assert out["permission_mode"] == "auto" and "备用会话就绪" in out["prompt"]
    assert (home.root / "spares" / "S1").is_dir()
    # Being made: the new session is listed as the spare it is about to be.
    making = who(h, "s-1", home.root / "spares" / "S1")
    assert making.pending and making.pending_role == "spare" and making.spare_id == "S1"
    h.run("spare_reconcile", spare_id="S1", outcome="created", session_ref="s-1")
    assert who(h, "s-1", home.root / "spares" / "S1").role == "spare"
    spare(h, "s-2")
    # The default target is 2 (scheduling.spare.count).
    assert reason_of(lambda: h.run("spare_start", user_turn=True)) == "spare_pool_full"
    # A session already bound elsewhere cannot be a spare.
    h3 = Harness(home, {"scheduling": {"spare": {"enabled": True, "count": 3}}})
    sid = h3.run("spare_start", user_turn=True)["events"][0]["data"]["spare_id"]
    assert (
        reason_of(
            lambda: h3.run("spare_reconcile", spare_id=sid, outcome="created", session_ref="s-1")
        )
        == "session_in_use"
    )
    h3.run("spare_reconcile", spare_id=sid, outcome="not_created")
    assert not (home.root / "spares" / sid).exists()  # its empty folder is removed


@pytest.mark.use_case(POOL)
def test_spare_pool_off(home: Home) -> None:
    h = Harness(home, {"scheduling": {"spare": {"enabled": False, "count": 2}}})
    assert reason_of(lambda: h.run("spare_start", user_turn=True)) == "spare_disabled"
    assert pool(h) == {}


@pytest.mark.use_case(POOL)
def test_attention_needs_and_retire(home: Home, inboxes: Callable[[str], FakeInbox]) -> None:
    h = Harness(home)
    assert pool(h)["needs"] == 2
    spare(h, "s-1")
    spare(h, "s-2")
    inboxes("s-1")
    inboxes("s-2")
    found = pool(h)
    assert [(a["spare_id"], a["host"]) for a in found["available"]] == [
        ("S2", "running"),
        ("S1", "running"),
    ]
    assert found["needs"] == 0 and found["retire"] == [] and found["verify"] == []
    # Too old (scheduling.spare.max_age_hours, 24 by default): both to retire.
    h.clock.now = "2026-11-06T01:00:00Z"
    assert [(r["spare_id"], r["reason"]) for r in pool(h)["retire"]] == [
        ("S2", "age"),
        ("S1", "age"),
    ]
    # Archived: closed, its folder removed, out of the pool.
    out = h.run("spare_close", spare_id="S1", outcome="archived", reason="age")
    assert out["events"][0]["data"]["folder_removed"] is True
    assert not (home.root / "spares" / "S1").exists()
    assert [r["spare_id"] for r in pool(h)["retire"]] == ["S2"]
    # The host refused to archive it: no longer in the pool, not reminded again.
    h.run("spare_close", spare_id="S2", outcome="failed", result="拒绝：会话正显示在屏幕上")
    assert pool(h)["needs"] == 2 and pool(h)["retire"] == []
    assert (
        h.query("SELECT status FROM spares WHERE spare_id = 'S2'")[0]["status"] == "retire_failed"
    )


@pytest.mark.use_case(POOL)
def test_a_stopped_spare_is_checked_not_retired(
    home: Home, inboxes: Callable[[str], FakeInbox]
) -> None:
    """T380: after the app restarted no spare session's process runs. The sessions are still in
    the host: kept and checked, not retired; only those the user archived or deleted leave."""
    h = Harness(home, {"scheduling": {"spare": {"enabled": True, "count": 3}}})
    for session in ("s-1", "s-2", "s-3"):
        spare(h, session)
    found = pool(h)  # none in the host's registry: the app restarted
    assert [(a["spare_id"], a["running"], a["host"]) for a in found["available"]] == [
        ("S3", False, "unverified"),
        ("S2", False, "unverified"),
        ("S1", False, "unverified"),
    ]
    assert [v["spare_id"] for v in found["verify"]] == ["S3", "S2", "S1"]
    # Not retired, and nothing to add: they are still the pool.
    assert found["retire"] == [] and found["needs"] == 0
    # get_session: S1 still there, S2 archived in the sidebar, S3 deleted.
    out = h.run("spare_check", spare_id="S1", outcome="present", result='{"isArchived": false}')
    assert [e["type"] for e in out["events"]] == ["spare.checked"]
    assert out["events"][0]["data"]["outcome"] == "present"
    archived = h.run(
        "spare_check", spare_id="S2", outcome="archived", result='{"isArchived": true}'
    )
    gone = h.run("spare_check", spare_id="S3", outcome="missing", result="session not found")
    for result, host in ((archived, "archived"), (gone, "missing")):
        event = result["events"][0]
        assert event["type"] == "spare.closed"
        assert event["data"]["outcome"] == "missing" and event["data"]["reason"] == "gone"
        assert event["data"]["host"] == host and event["data"]["folder_removed"] is True
    assert (home.root / "spares" / "S1").is_dir()
    assert not (home.root / "spares" / "S2").exists() and not (home.root / "spares" / "S3").exists()
    found = pool(h)
    assert [(a["spare_id"], a["host"]) for a in found["available"]] == [("S1", "checked")]
    # Checked once: not listed again; the two gone are added in the user's turn.
    assert found["verify"] == [] and found["retire"] == [] and found["needs"] == 2
    statuses = h.query("SELECT spare_id, status, close_reason FROM spares ORDER BY number")
    assert [(r["spare_id"], r["status"], r["close_reason"]) for r in statuses] == [
        ("S1", "available", None),
        ("S2", "closed", "gone"),
        ("S3", "closed", "gone"),
    ]
    # Only a spare still waiting in the pool is checked.
    assert reason_of(lambda: h.run("spare_check", spare_id="S2", outcome="present")) == (
        "invalid_spare"
    )
    assert reason_of(lambda: h.run("spare_check", spare_id="S1", outcome="gone")) == (
        "invalid_input"
    )
    # Running again (here: a process published for it): running, whatever the check said.
    inboxes("s-1")
    assert pool(h)["available"][0]["host"] == "running"


@pytest.mark.use_case(POOL)
def test_stop_hook_reminds_in_the_users_turn(
    home: Home, inboxes: Callable[[str], FakeInbox]
) -> None:
    h = Harness(home, YOUNG)  # hooks read the real clock, the harness's is in the past
    prompt = {"prompt": "补充备用会话", "session_id": "orch-1"}
    # A fresh install where nothing has asked for a session yet: no reminder.
    assert hook(h, "orch-1", "UserPromptSubmit", home.root, **prompt) is None
    assert hook(h, "orch-1", "Stop", home.root) is None
    # Once tsw is in use (here: a task has a session), the user's turn fills the pool.
    h.register("T001")
    h.plan("T001")
    h.dispatch("T001")
    hook(h, "orch-1", "UserPromptSubmit", home.root, **prompt)
    stop = hook(h, "orch-1", "Stop", home.root)
    assert stop["decision"] == "block" and "spare_start" in stop["reason"]
    # A turn begun by another session: no reminder to add (no session can be made then).
    hook(h, "orch-1", "UserPromptSubmit", home.root, prompt='<cross-session-message from="x">hi')
    assert hook(h, "orch-1", "Stop", home.root) is None
    # A spare session whose process is not running: reminded in any turn.
    spare(h, "s-1")
    hook(h, "orch-1", "UserPromptSubmit", home.root, prompt='<cross-session-message from="x">hi')
    stop = hook(h, "orch-1", "Stop", home.root)
    # Its process is not running (no registry entry): checked, not archived (T380).
    assert stop["decision"] == "block" and "spare_check" in stop["reason"]
    assert "get_session" in stop["reason"] and "spares.verify" in stop["reason"]
    assert "spare_close" not in stop["reason"] and "spare_start" not in stop["reason"]
    h.run("spare_check", spare_id="S1", outcome="present")
    hook(h, "orch-1", "UserPromptSubmit", home.root, prompt='<cross-session-message from="x">hi')
    assert hook(h, "orch-1", "Stop", home.root) is None
    # Too old (the default max_age_hours against the real clock): retiring archives, reminded
    # in any turn.
    Harness(home)
    hook(h, "orch-1", "UserPromptSubmit", home.root, prompt='<cross-session-message from="x">hi')
    stop = hook(h, "orch-1", "Stop", home.root)
    assert stop["decision"] == "block" and "spare_close" in stop["reason"]
    assert "S1（建立超过" in stop["reason"] and "spare_check" not in stop["reason"]
    del inboxes


# ---------------------------------------------------------------------- claimed for a task


def repo_harness(home: Home, tmp_path: Path) -> tuple[Harness, Path]:
    repo = checkout(tmp_path)
    return Harness(home, {"repositories": {"demo": {"path": str(repo), "aliases": ["d"]}}}), repo


def claim(h: Harness, task_id: str = "T001") -> dict[str, Any]:
    h.register(task_id)
    h.plan(task_id)
    h.run("task_dispatch", task_id=task_id, user_turn=False, spare=True)
    return h.run(
        "attempt_start", task_id=task_id, purpose="dispatch", user_turn=False, spare="auto"
    )


@pytest.mark.use_case(TASK)
@pytest.mark.transition("T07")
@pytest.mark.transition("T08")
def test_a_spare_takes_a_repository_task(
    home: Home, tmp_path: Path, inboxes: Callable[[str], FakeInbox]
) -> None:
    h, repo = repo_harness(home, tmp_path)
    h.register("T001")
    h.plan("T001")
    # No spare yet: a turn that is not the user's cannot dispatch at all.
    assert (
        reason_of(lambda: h.run("task_dispatch", task_id="T001", user_turn=False, spare=True))
        == "no_spare"
    )
    spare(h, "s-1")
    # In the user's own turn the orchestrator creates the session instead.
    assert (
        reason_of(lambda: h.run("task_dispatch", task_id="T001", user_turn=True, spare=True))
        == "spare_in_user_turn"
    )
    h.run("task_dispatch", task_id="T001", user_turn=False, spare=True)
    assert (
        reason_of(
            lambda: h.run(
                "attempt_start", task_id="T001", purpose="dispatch", user_turn=True, spare="auto"
            )
        )
        == "spare_in_user_turn"
    )
    out = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=False, spare="auto")
    started, claimed = out["events"]
    assert started["type"] == "attempt.start_requested" and claimed["type"] == "spare.claimed"
    worktree = home.root / "work" / "T001" / "a1" / "demo"
    assert started["data"]["spare"] == "S1" and started["data"]["session_name"] == "spare-s1"
    assert started["data"]["spare_target"] == str(worktree)
    assert started["data"]["session_title"] == "[备用] S1"
    assert started["data"]["worktree"]["by_session"] is True
    assert claimed["data"] == {
        "spare_id": "S1",
        "session_ref": "s-1",
        "as": "task",
        "task_id": "T001",
        "attempt": "a1",
        "via": "orchestrator",
        "target": str(worktree),
        "target_branch": "tsw/t001-a1",
    }
    # tsw planned the worktree but did not make it: the session makes it, so it may move there.
    assert not worktree.exists()
    assert out["session_id"] == "s-1" and "[TaskSteward 派发]" in out["claim_message"]
    assert (
        "git -C" in out["claim_message"] and "worktree add -b tsw/t001-a1" in out["claim_message"]
    )
    brief = (home.root / "runs" / "T001" / "a1" / "brief.md").read_text(encoding="utf-8")
    assert "由备用会话 S1 认领" in brief
    # Bound to the spare session, no other.
    common = {"task_id": "T001", "attempt": "a1", "generation": 1, "brief_delivered": True}

    def bind(ref: str) -> None:
        h.run("attempt_reconcile", outcome="created", session_ref=ref, **common)

    assert reason_of(lambda: bind("other")) == "spare_session_mismatch"
    bind("s-1")
    assert h.status("T001") == "in_progress"
    spare_dir = home.root / "spares" / "S1"
    worker = who(h, "s-1", spare_dir)
    # Still in the spare's folder: consistent, but only the task's paths are writable.
    assert worker.role == "worker" and worker.cwd_consistent and worker.spare_id == "S1"
    assert not any(str(r).startswith(str(spare_dir)) for r in worker.writable_roots)
    # The session runs the command it was given; then it records the move (DN038 step 3).
    caller = Caller(role="worker", session_id="s-1", machine=MACHINE)
    assert (
        reason_of(lambda: h.run("spare_moved", caller, task_id="T001", outcome="moved"))
        == "spare_target_missing"
    )
    command = out["claim_message"].split("`")[1]
    # The session's shell takes it as one POSIX command line (review r1 F4).
    subprocess.run(shlex.split(command), check=True, capture_output=True)
    assert git(worktree, "rev-parse", "--abbrev-ref", "HEAD") == "tsw/t001-a1"
    del repo
    moved = Server(home, {SESSION_ENV: "s-1"}, spare_dir).call("spare_moved", {"outcome": "moved"})
    assert moved["events"][0]["type"] == "spare.moved"
    assert moved["wake"]["send"] is True and moved["wake"]["session_id"] == "orch-1"
    assert "[TaskSteward 开始]" in moved["wake"]["message"] and "s-1" in moved["wake"]["message"]
    # The start message came before the move took effect: told to end the turn and ask again.
    start = moved["start_message"]
    early = hook(h, "s-1", "UserPromptSubmit", spare_dir, prompt=f"<cross-session-message>{start}")
    assert "目录还没移到" in early["hookSpecificOutput"]["additionalContext"]
    later = hook(h, "s-1", "UserPromptSubmit", worktree, prompt=f"<cross-session-message>{start}")
    assert later is None or "目录还没移到" not in json.dumps(later, ensure_ascii=False)
    # The session's title is renamed from the spare's to the task's (DN037).
    titles = h.query("SELECT base, known FROM session_titles WHERE task_id = 'T001'")
    assert titles == [{"base": "T001 任务 T001", "known": "[备用] S1"}]


@pytest.mark.use_case(TASK)
def test_a_spare_takes_a_task_without_a_checkout(home: Home) -> None:
    h = Harness(home)  # the harness's repository has no checkout on this machine
    spare(h, "s-1")
    out = claim(h)
    target = home.root / "work" / "T001" / "a1" / "S1"
    assert out["target"] == str(target) and "mkdir -p" in out["claim_message"]
    assert not target.exists()


@pytest.mark.use_case(TASK)
@pytest.mark.transition("T09")
def test_a_spare_not_reached_leaves_the_pool(home: Home) -> None:
    h = Harness(home)
    spare(h, "s-1")
    claim(h)
    out = h.run(
        "attempt_reconcile", task_id="T001", attempt="a1", generation=1, outcome="not_created"
    )
    assert [e["type"] for e in out["events"]][:2] == ["spare.lost", "attempt.not_created"]
    assert h.status("T001") == "ready"
    assert h.query("SELECT status FROM spares WHERE spare_id = 'S1'")[0]["status"] == "lost"


@pytest.mark.use_case(TASK)
@pytest.mark.transition("T07")
@pytest.mark.transition("T09")
def test_after_an_app_restart_a_stopped_spare_is_claimed(
    home: Home, inboxes: Callable[[str], FakeInbox]
) -> None:
    """T380: a spare session whose process stopped (the app restarted) is still claimed once the
    main session checked it is there; a running one goes first; the claim says it is not running
    so the main session looks again before binding."""
    h = Harness(home, YOUNG)
    spare(h, "s-1")
    spare(h, "s-2")
    for task_id in ("T001", "T002", "T003"):
        h.register(task_id)
        h.plan(task_id)
    main = Server(home, {SESSION_ENV: "orch-1"}, home.root)

    def dispatch(task_id: str, which: str = "auto") -> dict[str, Any]:
        main.call("task_dispatch", {"task_id": task_id, "user_turn": False, "spare": True})
        return main.call(
            "attempt_start",
            {"task_id": task_id, "purpose": "dispatch", "user_turn": False, "spare": which},
        )

    # No process runs and nothing was checked: no claim, the ones to check are named.
    with pytest.raises(TswError) as exc:
        main.call("task_dispatch", {"task_id": "T001", "user_turn": False, "spare": True})
    assert exc.value.details["reason"] == "no_spare"
    assert exc.value.details["unverified"] == ["S2", "S1"]
    h.run("spare_check", spare_id="S2", outcome="present")
    inboxes("s-1")  # S1 runs (older than S2): taken first
    first = dispatch("T001")
    assert first["spare_id"] == "S1" and first["running"] is True
    second = dispatch("T002")
    assert second["spare_id"] == "S2" and second["session_id"] == "s-2"
    assert second["running"] is False and "[TaskSteward 派发]" in second["claim_message"]
    # get_session found it archived meanwhile: not bound, the spare leaves the pool, T002 ready.
    out = h.run(
        "attempt_reconcile", task_id="T002", attempt="a1", generation=1, outcome="not_created"
    )
    assert [e["type"] for e in out["events"]][:2] == ["spare.lost", "attempt.not_created"]
    assert h.status("T002") == "ready"
    # Its own number, never checked: refused the same way (abandoned, T003 ready again), even
    # with another spare to take.
    spare(h, "s-3")
    spare(h, "s-4")
    inboxes("s-4")
    main.call("task_dispatch", {"task_id": "T003", "user_turn": False, "spare": True})
    start = {
        "task_id": "T003",
        "purpose": "dispatch",
        "user_turn": False,
        "spare": "S3",
        "command_id": "claim-t003",
    }
    third = main.call("attempt_start", start)
    assert third["abandoned"] is True and third["reason"] == "no_spare"
    assert third["unverified"] == ["S3"] and h.status("T003") == "ready"
    # The same command_id again: answered from the ledger, still naming the one to check
    # (PR #110 review).
    again = main.call("attempt_start", start)
    assert again["duplicate"] is True and again["abandoned"] is True
    assert again["reason"] == "no_spare" and again["unverified"] == ["S3"]


@pytest.mark.use_case(TASK)
def test_a_taken_over_worktree_cannot_take_a_spare(home: Home, tmp_path: Path) -> None:
    h, _ = repo_harness(home, tmp_path)
    h.register("T001")
    h.plan("T001")
    h.dispatch("T001")  # a1 made its worktree in the user's turn
    h.run("attempt_update", task_id="T001", attempt="a1", event="lost", evidence="会话不在了")
    spare(h, "s-1")
    h.run("task_dispatch", task_id="T001", user_turn=False, spare=True)
    out = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=False, spare="S1")
    # The session could not move into a worktree it did not make: the dispatch is abandoned.
    assert out["abandoned"] is True
    # Its directory (given outside work/ by the harness) or its worktree: either way not one the
    # session could make.
    assert out["reason"] in ("spare_dir_exists", "spare_dir_mismatch")
    assert [e["type"] for e in out["events"]] == ["attempt.dispatch_abandoned"]
    assert h.status("T001") == "ready"
    assert h.query("SELECT status FROM spares")[0]["status"] == "available"


@pytest.mark.use_case(TASK)
@pytest.mark.transition("T09")
def test_a_claim_that_fails_after_the_dispatch_is_abandoned(home: Home) -> None:
    """Review r1 F2/F3: taken meanwhile, too old, or none running: the task is ready again,
    its slot free and listed to start, never left dispatching."""
    h = Harness(home, {"scheduling": {"max_workers": 1}})
    spare(h, "s-1")
    h.register("T001")
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=False, spare=True)
    # The Dashboard took S1 between the dispatch and the claim.
    user = Caller(role="user", session_id=None, machine=MACHINE)
    source = {
        "channel": "status-app",
        "principal": "me",
        "message_ref": "status-app:x:1",
        "text": "hi",
        "target": ["spare", "S1", "chat"],
    }
    h.run("spare_claim", user, spare_id="S1", user_source=source)
    out = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=False, spare="S1")
    assert out["abandoned"] is True and out["reason"] == "spare_unavailable"
    assert h.status("T001") == "ready"
    with h.ledger.view() as conn:
        listed = inbox_mod.attention(conn, h.ledger.storage, h.config, None, h.clock.now)
    assert {"task_id": "T001"} in listed["to_start"]
    # Too old: neither picked by auto nor taken by its number.
    spare(h, "s-2")
    h.clock.now = "2026-11-07T00:00:00Z"
    assert (
        reason_of(lambda: h.run("task_dispatch", task_id="T001", user_turn=False, spare=True))
        == "no_spare"
    )
    h.clock.now = "2026-11-05T00:00:00Z"
    h.run("task_dispatch", task_id="T001", user_turn=False, spare=True)
    h.clock.now = "2026-11-07T00:00:00Z"
    out = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=False, spare="S2")
    assert out["reason"] == "spare_expired" and h.status("T001") == "ready"
    # None the host runs or the main session checked (the MCP server says so): abandoned as
    # well, naming those to check (T380).
    h.clock.now = "2026-11-05T00:00:00Z"
    h.run("task_dispatch", task_id="T001", user_turn=False, spare=True)
    token = spares_mod.HOST_POOL.set({"S2": spares_mod.UNVERIFIED})
    try:
        out = h.run(
            "attempt_start", task_id="T001", purpose="dispatch", user_turn=False, spare="auto"
        )
    finally:
        spares_mod.HOST_POOL.reset(token)
    assert out["reason"] == "no_spare" and h.status("T001") == "ready"
    assert out["unverified"] == ["S2"]
    # The slot was freed each time: another task can be dispatched in the user's turn.
    h.register("T002")
    h.plan("T002")
    h.dispatch("T002")


@pytest.mark.use_case(POOL)
def test_the_main_session_may_create_a_recorded_spare(home: Home) -> None:
    """Review r1 F1: CC-B9 lets start_session through for the spare spare_start recorded."""
    h = Harness(home)
    h.run("spare_start", user_turn=True)
    tool = "mcp__ccd_session__start_session"
    ok = hook(h, "orch-1", "PreToolUse", home.root, tool_name=tool, tool_input={"name": "spare-s1"})
    assert ok is None
    other = hook(
        h, "orch-1", "PreToolUse", home.root, tool_name=tool, tool_input={"name": "spare-s9"}
    )
    assert other["hookSpecificOutput"]["permissionDecision"] == "deny"
    h.run("spare_reconcile", spare_id="S1", outcome="created", session_ref="s-1")
    again = hook(
        h, "orch-1", "PreToolUse", home.root, tool_name=tool, tool_input={"name": "spare-s1"}
    )
    assert again["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.use_case(TASK)
def test_the_command_quotes_every_argument(home: Home, tmp_path: Path) -> None:
    """Review r1 F4: a legal branch name with shell characters stays one argument."""
    repo = checkout(tmp_path)
    h = Harness(
        home,
        {
            "repositories": {"demo": {"path": str(repo), "aliases": ["d"]}},
            "worktrees": {"branch_pattern": "tsw/{task_id_lower}-{attempt};x$y"},
        },
    )
    spare(h, "s-1")
    out = claim(h)
    command = out["claim_message"].split("`")[1]
    words = shlex.split(command)
    assert words[:6] == ["git", "-C", str(repo).replace("\\", "/"), "worktree", "add", "-b"]
    assert words[6] == "tsw/t001-a1;x$y"
    subprocess.run(words, check=True, capture_output=True)
    assert git(Path(out["target"]), "rev-parse", "--abbrev-ref", "HEAD") == "tsw/t001-a1;x$y"


@pytest.mark.use_case(TASK)
def test_auto_picks_a_running_spare(home: Home, inboxes: Callable[[str], FakeInbox]) -> None:
    h = Harness(home, YOUNG)  # the MCP server reads the real clock
    spare(h, "s-1")
    spare(h, "s-2")
    inboxes("s-1")  # the newer S2 is not running
    h.register("T001")
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=False, spare=True)
    server = Server(home, {SESSION_ENV: "orch-1"}, home.root)
    out = server.call(
        "attempt_start",
        {"task_id": "T001", "purpose": "dispatch", "user_turn": False, "spare": "auto"},
    )
    assert out["spare_id"] == "S1" and out["session_id"] == "s-1"


# ---------------------------------------------------------------------- the user's conversation


@pytest.mark.use_case(CHAT)
def test_a_message_from_the_user_claims_a_spare(home: Home) -> None:
    h = Harness(home)
    spare(h, "s-1")
    folder = home.root / "spares" / "S1"
    start = hook(h, "s-1", "SessionStart", folder)
    assert "备用会话 S1" in start["hookSpecificOutput"]["additionalContext"]
    # CC-B10: no session, timer or pull request before it is claimed; commands are the host's.
    start_tool = "mcp__ccd_session__start_session"
    denied = hook(h, "s-1", "PreToolUse", folder, tool_name=start_tool, tool_input={"name": "x"})
    assert "CC-B10" in denied["hookSpecificOutput"]["permissionDecisionReason"]
    assert (
        hook(h, "s-1", "PreToolUse", folder, tool_name="Bash", tool_input={"command": "ls"}) is None
    )
    # Its own first prompt (the app puts the background before it) claims nothing.
    first = (
        "Background (from the session that started this one): …\n\n你是 TaskSteward 的备用会话 S1"
    )
    assert hook(h, "s-1", "UserPromptSubmit", folder, prompt=first) is None
    assert h.query("SELECT status FROM spares")[0]["status"] == "available"
    with h.ledger.view() as conn:
        label = all_labels(conn)["s-1"][0]
        assert (label["text"], label["short"]) == ("spare S1", "s")
    note = hook(h, "s-1", "UserPromptSubmit", folder, prompt="帮我查一下 workdeck 的日志")
    assert "set_session_title" in note["hookSpecificOutput"]["additionalContext"]
    row = h.query("SELECT status, claimed_as, claim_via FROM spares")[0]
    assert row == {"status": "claimed", "claimed_as": "chat", "claim_via": "direct"}
    now = who(h, "s-1", folder)
    assert now.role == "none" and now.claimed_as == "chat"
    # No longer held back: the user's conversation is the user's.
    assert (
        hook(h, "s-1", "PreToolUse", folder, tool_name=start_tool, tool_input={"name": "x"}) is None
    )
    with h.ledger.view() as conn:
        label = all_labels(conn)["s-1"][0]
        assert (label["text"], label["short"]) == ("chat S1", "c")


@pytest.mark.use_case(NEW_TASK)
def test_dashboard_new_task_goes_to_the_orchestrator(
    home: Home, inboxes: Callable[[str], FakeInbox]
) -> None:
    h = Harness(home, YOUNG)
    app = StatusApp(home, token="t" * 32)
    app.sessions_dir = session_inbox.sessions_dir()
    # The page: 「＋ 新建任务」 beside the title, with the spare count; no 「备用 N」 tile (T375).
    page = app.page("t" * 32)
    # The header is marked when it has the entry; CSS keys on the class, not :has() (T375).
    assert '<header class="hero board-hero with-new" id="hero">' in page
    header = page.split('id="hero">')[1].split("</header>")[0]
    entry = header.split('id="new-task"')[1].split("</button>")[0]
    assert 'class="new-btn"' in header and "新建任务" in entry
    assert '<span class="short">新建</span>' in entry
    assert '<span class="nt-n zero"' in entry and ">0</span>" in entry
    tiles = page.split('<section class="tiles">')[1].split("</section>")[0]
    assert 'id="new-task"' not in tiles
    assert "spare-tile" not in page and "<span>备用</span>" not in page
    assert 'id="new-session"' not in page
    # The offline page has no entry: only the app can send a request.
    with h.ledger.view() as conn:
        offline = status_render(conn)
    assert (
        'id="new-task"' not in offline and '<header class="hero board-hero" id="hero">' in offline
    )
    words = "给 workdeck 门户加一个深色主题"
    # The orchestrator is not running: nothing written, the words are kept on the page.
    status, out = app.new_task({"text": words, "command_id": "new-task-0001"})
    assert status == 409 and out["code"] == "not_running" and out["session_id"] == "orch-1"
    spare(h, "s-1")
    inboxes("s-1")
    spare(h, "s-2")  # its process does not run (the app restarted): still there, listed (T380)
    main = inboxes("orch-1")
    assert [a["spare_id"] for a in app.spares()["available"]] == ["S2", "S1"]
    assert '<span class="nt-n" title="可用的备用会话">2</span>' in app.page("t" * 32)
    # The main session found it archived: it left the pool. The count is what the dialog lists,
    # not every recorded spare (PR #97 review).
    h.run("spare_check", spare_id="S2", outcome="archived")
    assert [a["spare_id"] for a in app.spares()["available"]] == ["S1"]
    assert '<span class="nt-n" title="可用的备用会话">1</span>' in app.page("t" * 32)
    status, out = app.new_task({"text": words, "command_id": "new-task-0002"})
    assert status == 200 and out["state"] == "sent" and out["session_id"] == "orch-1"
    assert out["href"] == "claude://claude.ai/epitaxy/orch-1"
    assert [a["spare_id"] for a in out["pool"]["available"]] == ["S1"]
    [sent] = main.wait(1)
    assert sent["from"] == "tsw-dashboard"
    assert sent["message"]["content"] == f"[TaskSteward Dashboard 新建任务 new-task-0002]\n{words}"
    assert sent["message"]["content"] == tagged("new-task-0002", words)
    # Nothing recorded and no spare claimed: the orchestrator takes it from here.
    statuses = h.query("SELECT spare_id, status FROM spares ORDER BY number")
    assert [(r["spare_id"], r["status"]) for r in statuses] == [
        ("S1", "available"),
        ("S2", "closed"),  # the check above
    ]
    # The same submission again: answered from memory, written once.
    status, again = app.new_task({"text": words, "command_id": "new-task-0002"})
    assert status == 200 and again["duplicate"] is True
    assert len(main.wait(2, timeout=1)) == 1
    status, other = app.new_task({"text": "别的", "command_id": "new-task-0002"})
    assert status == 409 and other["code"] == "command_reused"
    # Too long, empty, or no command_id: refused before anything is written.
    assert app.new_task({"text": "x" * 5000, "command_id": "new-task-0003"})[0] == 400
    assert app.new_task({"text": "  ", "command_id": "new-task-0004"})[0] == 400
    assert app.new_task({"text": "x"})[0] == 400
    assert len(main.wait(2, timeout=1)) == 1


@pytest.mark.use_case(NEW_TASK)
def test_dashboard_new_task_without_an_orchestrator(home: Home) -> None:
    h = Harness(home, YOUNG)
    h.ledger.commit(lease.release("orch-1", machine=MACHINE, actor=ORCH.actor()))
    app = StatusApp(home, token="t" * 32)
    app.sessions_dir = session_inbox.sessions_dir()
    status, out = app.new_task({"text": "开始一个任务", "command_id": "new-task-0005"})
    assert status == 409 and out["code"] == "no_orchestrator"


@pytest.mark.use_case(NEW_TASK)
@pytest.mark.transition("G-USER")
def test_the_orchestrator_takes_a_dashboard_request_in_a_turn_it_cannot_create_in(
    home: Home, tmp_path: Path, inboxes: Callable[[str], FakeInbox]
) -> None:
    """M-T363-11: a task taken in where no session can be created is dispatched to a spare."""
    h = Harness(home, {**YOUNG, "routine": {"enabled": False}})
    h.register("T001")
    h.plan("T001")
    transcript = tmp_path / "orch.jsonl"
    transcript.write_text("", encoding="utf-8")
    words = tagged("new-task-0006", "给门户加深色主题")
    # Begun by the Dashboard's message: not the user's turn, nothing to remind of.
    started, stop = turn(h, "orch-1", transcript, "p-1", words, origin=DASHBOARD_ORIGIN)
    assert stop is None
    told = started["hookSpecificOutput"]["additionalContext"] if started else ""
    assert "Dashboard 发来的新建任务" in told and "new-task-0006" in told
    # Arriving in the middle of the user's own turn does not make that turn another's (review F1).
    assert "标记不说明消息由谁输入" in told and "这一轮仍是用户的" in told
    # Another session's message with the same tag is not the user's: no such hint.
    quoted = f'<cross-session-message from="w">{words}</cross-session-message>'
    assert hook(h, "orch-1", "UserPromptSubmit", home.root, prompt=quoted) is None
    _, stop = turn(h, "orch-1", transcript, "p-2", "开始 T001", origin=HUMAN)
    assert stop is not None and "T001" in stop["reason"]
    # A request that arrives in the middle of the user's own turn leaves it the user's: still
    # reminded to create sessions (review F1).
    fields = begin(h, transcript, "p-3", "开始 T001", HUMAN)
    wd.hook(h, "orch-1", "UserPromptSubmit", tagged("new-task-0008", "顺便做 X"), **fields)
    injected(transcript, tagged("new-task-0008", "顺便做 X"), DASHBOARD_ORIGIN)
    stop = wd.hook(h, "orch-1", "Stop", None, **fields)
    assert stop is not None and "T001" in stop["reason"]
    # The request becomes a task and goes to a spare in that same turn.
    spare(h, "s-1")
    inboxes("s-1")
    quoted = "用户 2026-11-29 经 Dashboard「新建任务」发给主会话的原话：给门户加深色主题"
    h.register("T002", goal=quoted)
    h.plan("T002")
    server = Server(home, {SESSION_ENV: "orch-1"}, home.root)
    server.call("task_dispatch", {"task_id": "T002", "user_turn": False, "spare": True})
    started = server.call(
        "attempt_start",
        {"task_id": "T002", "purpose": "dispatch", "user_turn": False, "spare": "auto"},
    )
    assert started["spare_id"] == "S1" and started["session_id"] == "s-1"
    # A decision on those words names where they came in; only the main session's channel may.
    h.complete("T003")
    source = {
        "channel": "main-session",
        "principal": "session-owner",
        "message_ref": "dashboard:new-task-0007",
        "text": "T003 验收",
        "via": "dashboard",
        "target": ["T003", 1, "accept"],
    }
    accepted = h.run("user_accept", task_id="T003", user_source=source)
    assert accepted["events"][0]["data"]["user_source"]["via"] == "dashboard"
    h.complete("T004")
    wrong = {**source, "channel": "in-session", "target": ["T004", 1, "accept"]}
    assert reason_of(lambda: h.run("user_accept", task_id="T004", user_source=wrong)) == "g_user"
    other = {**source, "via": "teams", "target": ["T004", 1, "accept"]}
    assert reason_of(lambda: h.run("user_accept", task_id="T004", user_source=other)) == "g_user"


@pytest.mark.use_case(CHAT)
def test_spare_claim_checks_the_page_command_in_its_commit(home: Home) -> None:
    """Review r4 F7 (kept with the tool, which no page calls since revision 2): one claim per
    page submission, checked inside the claim's own commit."""
    h = Harness(home)
    spare(h, "s-1")
    spare(h, "s-2")
    user = Caller(role="user", session_id=None, machine=MACHINE)

    def source(sid: str, ref: str) -> dict[str, Any]:
        return {
            "channel": "status-app",
            "principal": "me",
            "message_ref": ref,
            "text": "开始",
            "target": ["spare", sid, "chat"],
        }

    h.run(
        "spare_claim", user, spare_id="S2", user_source=source("S2", "a"), page_command="page-twice"
    )
    with pytest.raises(TswError) as refused:
        h.run(
            "spare_claim",
            user,
            spare_id="S1",
            user_source=source("S1", "b"),
            page_command="page-twice",
        )
    assert refused.value.details.get("reason") == "page_command_claimed"
    statuses = {r["spare_id"]: r["status"] for r in h.query("SELECT spare_id, status FROM spares")}
    assert statuses == {"S1": "available", "S2": "claimed"}


@pytest.mark.use_case(CHAT)
def test_spare_claim_tool_is_the_users(home: Home) -> None:
    h = Harness(home)
    spare(h, "s-1")
    source = {
        "channel": "status-app",
        "principal": "me",
        "message_ref": "status-app:x:1",
        "text": "hi",
        "target": ["spare", "S1", "chat"],
    }
    with pytest.raises(TswError):
        h.run("spare_claim", ORCH, spare_id="S1", user_source=source)
    user = Caller(role="user", session_id=None, machine=MACHINE)
    out = h.run("spare_claim", user, spare_id="S1", user_source=source)
    assert out["events"][0]["data"]["via"] == "status-app"
    assert reason_of(lambda: h.run("spare_claim", user, spare_id="S1", user_source=source)) == (
        "spare_unavailable"
    )
    with h.ledger.view() as conn:
        assert spares_mod.available(conn) == []


@pytest.mark.use_case(TASK)
def test_a_retried_dispatch_is_answered_from_the_ledger(
    home: Home, inboxes: Callable[[str], FakeInbox]
) -> None:
    """Review r2 F5: the host's answer is read after the ledger answered a retry, so the same
    command_id returns its first result even once the pool has changed."""
    h = Harness(home, YOUNG)
    spare(h, "s-1")
    h.register("T001")
    h.plan("T001")
    running = inboxes("s-1")
    server = Server(home, {SESSION_ENV: "orch-1"}, home.root)
    request = {"task_id": "T001", "user_turn": False, "spare": True, "command_id": "dispatch-k1"}
    first = server.call("task_dispatch", request)
    assert first["duplicate"] is False and h.status("T001") == "dispatching"
    running.close()
    for found in session_inbox.sessions_dir().glob("*.json"):
        found.unlink()  # the host no longer runs S1
    again = server.call("task_dispatch", request)
    assert again["duplicate"] is True
    assert [e["sequence"] for e in again["events"]] == [e["sequence"] for e in first["events"]]
    # Without the host running a spare, a new dispatch is refused before anything is recorded.
    h.register("T002")
    h.plan("T002")
    with pytest.raises(TswError) as refused:
        server.call("task_dispatch", {"task_id": "T002", "user_turn": False, "spare": True})
    assert refused.value.details.get("reason") == "no_spare" and h.status("T002") == "ready"


@pytest.mark.use_case(TASK)
def test_retried_calls_give_back_what_to_send(
    home: Home, inboxes: Callable[[str], FakeInbox]
) -> None:
    """PR #95: a retried call (same command_id) returns the parts the orchestrator acts on, and
    the move reaches the inbox even when no one was woken."""
    h = Harness(home, YOUNG)
    server = Server(home, {SESSION_ENV: "orch-1"}, home.root)
    made = server.call("spare_start", {"user_turn": True, "command_id": "spare-start-k1"})
    again = server.call("spare_start", {"user_turn": True, "command_id": "spare-start-k1"})
    assert again["duplicate"] is True
    for key in ("prompt", "title", "session_name", "background", "permission_mode", "cwd"):
        assert again[key] == made[key], key
    h.run("spare_reconcile", spare_id="S1", outcome="created", session_ref="s-1")
    inboxes("s-1")
    h.register("T001")
    h.plan("T001")
    server.call("task_dispatch", {"task_id": "T001", "user_turn": False, "spare": True})
    request = {
        "task_id": "T001",
        "purpose": "dispatch",
        "user_turn": False,
        "spare": "auto",
        "command_id": "claim-k1",
    }
    first = server.call("attempt_start", request)
    second = server.call("attempt_start", request)
    assert second["duplicate"] is True
    for key in ("spare_id", "session_id", "generation", "claim_message", "target"):
        assert second[key] == first[key], key
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=first["generation"],
        outcome="created",
        session_ref="s-1",
        brief_delivered=True,
    )
    Path(first["target"]).mkdir(parents=True)
    worker = Server(home, {SESSION_ENV: "s-1"}, home.root / "spares" / "S1")
    moved = worker.call("spare_moved", {"outcome": "moved", "command_id": "moved-k1"})
    retried = worker.call("spare_moved", {"outcome": "moved", "command_id": "moved-k1"})
    assert retried["duplicate"] is True and retried["start_message"] == moved["start_message"]
    assert moved["start_message"] in retried["wake"]["message"]
    # In the orchestrator's inbox until acknowledged, whatever the configuration lists.
    with h.ledger.view() as conn:
        listed = inbox_mod.inbox(conn, h.ledger.storage, h.config)
    found = [i for i in listed if i["type"] == "spare.moved"]
    assert found and found[0]["data"]["start_message"] == moved["start_message"]
