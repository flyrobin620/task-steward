"""Identity, hooks, inbox, attention and the status page against a real data directory."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.machine_harness import ORCH, Harness
from tests.support import flow_layouts, slack
from tsw.cli import main as cli_main
from tsw.commands import Command
from tsw.config import load_config
from tsw.errors import TswError
from tsw.events import EventDraft
from tsw.guard import rules as rules_mod
from tsw.home import Home
from tsw.host import inbox as inbox_mod
from tsw.host.guard import run_hook
from tsw.host.identity import SESSION_ENV, resolve
from tsw.host.mcp import Server, serve
from tsw.hosts.claude_code.hooks import Guard
from tsw.hosts.claude_code.integration import clear_worker_settings, render_instructions
from tsw.ledger import Ledger
from tsw.machine.base import Caller
from tsw.storage.fs import FsStorage

mark = pytest.mark


# The spare pool off (DN038): these tests are about prestarting only.
NO_SPARES = {"spare": {"enabled": False, "count": 2, "max_age_hours": 24}}


@pytest.fixture
def h(home: Home) -> Harness:
    return Harness(home)


def guard(h: Harness, session: str, cwd: Path, **payload: Any) -> Guard:
    g = Guard(h.home, {SESSION_ENV: session}, {"cwd": str(cwd), **payload})
    g.machine = "m1"
    g.ledger = Ledger(h.home, clock=h.clock, machine="m1")
    return g


def worker_task(h: Harness, tmp_path: Path) -> tuple[str, Path]:
    h.register("T001")
    h.plan("T001")
    workdir = tmp_path / "wt" / "T001"
    workdir.mkdir(parents=True)
    h.run("task_dispatch", task_id="T001", workdir=str(workdir), user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)["events"][
        0
    ]["data"]
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=started["generation"],
        outcome="created",
        session_ref="w-1",
        brief_delivered=True,
    )
    return "w-1", workdir


@mark.use_case("UC-HOST-001")
def test_identity_by_session_and_directory(h: Harness, tmp_path: Path) -> None:
    session, workdir = worker_task(h, tmp_path)
    with h.ledger.view() as conn:
        worker = resolve(conn, h.home, {SESSION_ENV: session}, workdir)
        assert (worker.role, worker.task_id, worker.attempt, worker.cwd_consistent) == (
            "worker",
            "T001",
            "a1",
            True,
        )
        elsewhere = resolve(conn, h.home, {SESSION_ENV: session}, tmp_path)
        assert elsewhere.role == "worker" and not elsewhere.cwd_consistent
        assert resolve(conn, h.home, {SESSION_ENV: "orch-x"}, h.home.root).role == "orchestrator"
        assert resolve(conn, h.home, {SESSION_ENV: "orch-x"}, tmp_path).role == "none"
        assert resolve(conn, h.home, {}, h.home.root).role == "none"


@mark.use_case("UC-HOST-001")
def test_a_replaced_session_is_revoked_not_the_orchestrator(h: Harness, tmp_path: Path) -> None:
    session, workdir = worker_task(h, tmp_path)
    h.run("attempt_update", task_id="T001", attempt="a1", event="closed", evidence="closed")
    with h.ledger.view() as conn:
        for cwd in (workdir, h.home.root):
            who = resolve(conn, h.home, {SESSION_ENV: session}, cwd)
            assert (who.role, who.task_id, who.phase) == ("revoked", "T001", "closed")
    # It may no longer start sessions or set timers (CC-B10); its files are the host's to judge.
    for tool, tool_input in (
        ("mcp__ccd_session__start_session", {"name": "x"}),
        ("CronCreate", {"prompt": "<scheduled-task>x</scheduled-task>"}),
    ):
        refused = guard(h, session, workdir, tool_name=tool, tool_input=tool_input)
        reason = refused.run("PreToolUse") or {}
        assert "CC-B10" in json.dumps(reason, ensure_ascii=False)
    write = guard(
        h, session, workdir, tool_name="Write", tool_input={"file_path": str(workdir / "a.py")}
    )
    assert write.run("PreToolUse") is None
    bash = guard(h, session, h.home.root, tool_name="Bash", tool_input={"command": "ls"})
    assert bash.run("PreToolUse") is None
    read = guard(h, session, workdir, tool_name="Read", tool_input={"file_path": "a.py"})
    assert read.run("PreToolUse") is None
    assert guard(h, session, workdir).run("Stop") is None


@mark.use_case("UC-HOST-002")
def test_only_tsw_data_is_guarded_and_without_reading_the_ledger(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision 0008: a file edit is judged by its path alone and every tool but the few host
    control tools is allowed before the session is looked up, so neither opens the ledger,
    SQLite or ``commit.lock``: whatever the session is, the user's files and commands are the
    host's to judge."""
    session, workdir = worker_task(h, tmp_path)
    away = tmp_path / "away"
    away.mkdir()
    work = h.home.root / "work" / "T001" / "a1"

    def no_ledger(*args: object, **kwargs: object) -> None:
        raise AssertionError("the ledger was read")

    monkeypatch.setattr(Ledger, "view", no_ledger)
    monkeypatch.setattr(Ledger, "commit", no_ledger)
    monkeypatch.setattr("tsw.guard.rules.Rules.identity", no_ledger)
    allowed: list[tuple[str, dict[str, Any]]] = [
        ("Write", {"file_path": str(workdir / "a.py")}),
        ("Edit", {"file_path": str(work / "result.md")}),
        ("Write", {"file_path": str(tmp_path / "x.py")}),
        ("Write", {"file_path": str(tmp_path / "repo" / ".claude" / "settings.json")}),
        ("Write", {"file_path": str(work / ".claude" / "settings.local.json")}),
        ("Write", {"file_path": str(work / "repo" / "CLAUDE.md")}),
        ("MultiEdit", {"file_path": str(tmp_path / "u" / ".claude" / "projects" / "m.md")}),
        ("NotebookEdit", {"notebook_path": str(workdir / "n.ipynb")}),
        ("Bash", {"command": "git push origin HEAD"}),
        ("Bash", {"command": f'echo x > "{h.home.root.as_posix()}/ledger/events/a.jsonl"'}),
        ("PowerShell", {"command": "gh pr merge 1 --admin"}),
        ("Read", {"file_path": str(h.home.root / "ledger" / "events" / "x.jsonl")}),
        ("Grep", {"pattern": "x", "path": str(h.home.root)}),
        ("Glob", {"pattern": "**/*.md"}),
        ("mcp__plugin_task-steward_tsw__whoami", {}),
        ("mcp__workiq__fetch", {}),
    ]
    for cwd in (workdir, away, h.home.root):
        for who in (session, "orch-1", "nobody"):
            for tool, tool_input in allowed:
                decision = guard(h, who, cwd, tool_name=tool, tool_input=tool_input)
                assert decision.run("PreToolUse") is None, (tool, tool_input)
    # tsw's own data is refused by path alone too: no ledger either.
    for target, rule in (
        (h.home.root / "runs" / "T001" / "a1" / "brief.md", "CC-B1"),
        (h.home.root / "ledger" / "events" / "x.jsonl", "CC-B1"),
        (h.home.root / "cache" / "state.sqlite", "CC-B1"),
        (h.home.root / "config" / "task-steward.json", "CC-B1"),
        (h.home.root / "CLAUDE.md", "CC-B2"),
        (h.home.root / ".claude" / "settings.local.json", "CC-B2"),
        (h.home.root / ".claude" / "skills" / "tsw-orchestrate" / "SKILL.md", "CC-B2"),
    ):
        decision = guard(
            h, session, workdir, tool_name="Edit", tool_input={"file_path": str(target)}
        ).run("PreToolUse")
        assert decision is not None
        output = decision["hookSpecificOutput"]
        assert output["permissionDecision"] == "deny"
        assert output["permissionDecisionReason"].startswith(rule), output
    relative = guard(
        h, session, h.home.root, tool_name="Write", tool_input={"file_path": "views/STATUS.html"}
    )
    assert "CC-B1" in json.dumps(relative.run("PreToolUse"), ensure_ascii=False)


@mark.use_case("UC-HOST-002")
@mark.use_case("UC-CONFIG-002")
def test_the_user_may_switch_off_the_data_guardrails(home: Home, tmp_path: Path) -> None:
    """``guardrails.disabled`` (DN003 §3.5c) switches CC-B1 and CC-B2 off; the rules that guard
    the state machine stay on."""
    h = Harness(home, {"guardrails": {"disabled": ["CC-B1"]}})

    def write(target: Path) -> dict[str, Any] | None:
        edit = guard(
            h, "orch-1", h.home.root, tool_name="Write", tool_input={"file_path": str(target)}
        )
        return edit.run("PreToolUse")

    assert write(h.home.root / "ledger" / "events" / "x.jsonl") is None
    kept = write(h.home.root / ".claude" / "settings.json")
    assert "CC-B2" in json.dumps(kept, ensure_ascii=False)
    start = guard(
        h,
        "orch-1",
        h.home.root,
        tool_name="mcp__ccd_session__start_session",
        tool_input={"name": "t001-a1-g1", "cwd": str(tmp_path)},
    )
    assert "CC-B9" in json.dumps(start.run("PreToolUse"), ensure_ascii=False)
    config = h.home.path("config/task-steward.json")
    settings = json.loads(config.read_text(encoding="utf-8"))
    settings["guardrails"] = {"disabled": ["CC-B1", "CC-B2"]}
    config.write_text(json.dumps(settings), encoding="utf-8")
    assert write(h.home.root / ".claude" / "settings.json") is None
    assert write(h.home.root / "CLAUDE.md") is None


def _hook_edit(home: Home, target: Path) -> str | None:
    """The rule the real hook entry refuses an edit of ``target`` with; None when allowed."""
    body = {"cwd": str(home.root), "tool_name": "Write", "tool_input": {"file_path": str(target)}}
    out = run_hook("PreToolUse", home, {SESSION_ENV: "orch-1"}, json.dumps(body))
    if not out.stdout:
        return None
    reason = json.loads(out.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    return str(reason).split(" ", 1)[0]


@mark.use_case("UC-HOST-002")
@mark.use_case("UC-CONFIG-002")
def test_only_a_valid_configuration_switches_the_data_guardrails_off(home: Home) -> None:
    """A rejected configuration, or the machine-local file, never switches CC-B1 or CC-B2 off
    (DN003 §3.5c, §5): the guardrails stay on until the user's change is accepted."""
    h = Harness(home)
    ledger_file = h.home.root / "ledger" / "events" / "x.jsonl"
    claude_md = h.home.root / "CLAUDE.md"
    config = h.home.path("config/task-steward.json")
    local = h.home.path("config/task-steward.local.json")
    valid = json.loads(config.read_text(encoding="utf-8"))

    def write(path: Path, data: dict[str, Any]) -> None:
        path.write_text(json.dumps(data), encoding="utf-8")

    # The machine-local file may not set it: reported, never applied.
    write(local, {"guardrails": {"disabled": ["CC-B1"]}})
    loaded = load_config(h.home)
    assert not loaded.valid and loaded.get("guardrails.disabled") == []
    assert any("guardrails.disabled" in p for p in loaded.problems)
    assert _hook_edit(h.home, ledger_file) == "CC-B1"
    local.unlink()
    # A valid rule beside one that may not be switched off: the whole list is refused.
    write(config, {**valid, "guardrails": {"disabled": ["CC-B1", "CC-B8"]}})
    assert not load_config(h.home).valid
    assert _hook_edit(h.home, ledger_file) == "CC-B1"
    assert _hook_edit(h.home, claude_md) == "CC-B2"
    write(config, {**valid, "guardrails": {"disabled": "CC-B1"}})
    assert _hook_edit(h.home, ledger_file) == "CC-B1"
    # Accepted: CC-B1 is off, CC-B2 still on.
    write(config, {**valid, "guardrails": {"disabled": ["CC-B1"]}})
    assert load_config(h.home).valid
    assert _hook_edit(h.home, ledger_file) is None
    assert _hook_edit(h.home, claude_md) == "CC-B2"
    # Back to the default: both on again.
    write(config, valid)
    assert _hook_edit(h.home, ledger_file) == "CC-B1"


@mark.use_case("UC-HOST-002")
def test_an_edit_in_the_data_directory_reads_only_the_configuration(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision 0008: deciding an edit of tsw's own data reads the configuration once
    (``guardrails.disabled``) and never the ledger: no SQLite, no ``commit.lock``."""
    used: list[str] = []
    real_connect, real_lock = sqlite3.connect, FsStorage.lock
    real_load = rules_mod.load_config

    def connect(*args: Any, **kwargs: Any) -> Any:
        used.append("sqlite")
        return real_connect(*args, **kwargs)

    def lock(*args: Any, **kwargs: Any) -> Any:
        used.append("lock")
        return real_lock(*args, **kwargs)

    def load(*args: Any, **kwargs: Any) -> Any:
        used.append("config")
        return real_load(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    monkeypatch.setattr(FsStorage, "lock", lock)
    monkeypatch.setattr(rules_mod, "load_config", load)
    assert _hook_edit(h.home, h.home.root / "ledger" / "events" / "x.jsonl") == "CC-B1"
    assert used == ["config"]
    used.clear()
    assert _hook_edit(h.home, h.home.root / "work" / "T001" / "a1" / "r.md") is None
    assert _hook_edit(h.home, h.home.root.parent / "elsewhere" / "a.py") is None
    assert used == ["config"]  # inside the data directory but not tsw's: still no ledger


@mark.use_case("UC-HOST-002")
def test_orchestrator_cannot_edit_tsw_owned_files_or_start_unrecorded_sessions(h: Harness) -> None:
    ledger_file = h.home.root / "ledger" / "events" / "x.jsonl"
    edit = guard(
        h, "orch-1", h.home.root, tool_name="Write", tool_input={"file_path": str(ledger_file)}
    )
    assert edit.run("PreToolUse") is not None
    notes = guard(
        h,
        "orch-1",
        h.home.root,
        tool_name="Write",
        tool_input={"file_path": str(h.home.root / "notes.md")},
    )
    assert notes.run("PreToolUse") is None
    claude_md = guard(
        h,
        "orch-1",
        h.home.root,
        tool_name="Write",
        tool_input={"file_path": str(h.home.root / "CLAUDE.md")},
    )
    assert "CC-B2" in json.dumps(claude_md.run("PreToolUse"), ensure_ascii=False)
    start = guard(
        h,
        "orch-1",
        h.home.root,
        tool_name="mcp__ccd_session__start_session",
        tool_input={"name": "t001-a1-g1"},
    )
    assert start.run("PreToolUse") is not None
    h.register("T001")
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", workdir="w", user_turn=True)
    h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    assert start.run("PreToolUse") is None


@mark.use_case("UC-HOST-002")
def test_session_start_context_and_lease(h: Harness, tmp_path: Path) -> None:
    out = guard(h, "orch-1", h.home.root).run("SessionStart")
    assert out is not None
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "已持有调度租约" in text
    other = guard(h, "orch-2", h.home.root).run("SessionStart")
    assert other is not None and "只读运行" in other["hookSpecificOutput"]["additionalContext"]
    session, workdir = worker_task(h, tmp_path)
    worker = guard(h, session, workdir).run("SessionStart")
    assert worker is not None and "T001" in worker["hookSpecificOutput"]["additionalContext"]
    assert guard(h, "someone", tmp_path).run("SessionStart") is None


@mark.use_case("UC-HOST-002")
def test_stop_also_covers_the_window_before_review_start(h: Harness, tmp_path: Path) -> None:
    session, workdir = worker_task(h, tmp_path)
    path = h.home.path("runs/T001/a1/review/job.json")
    path.parent.mkdir(exist_ok=True)
    job = {
        "protocol": 2,
        "job_id": "a",
        "cycle": 1,
        "status": "starting",
        "expires": time.time() + 60,
    }
    path.write_text(json.dumps(job), encoding="utf-8")
    stop = guard(h, session, workdir).run("Stop")
    assert stop and "review_status" in stop["reason"]
    assert guard(h, session, workdir, stop_hook_active=True).run("Stop") is None
    for change in ({"cycle": 0}, {"expires": 0}):
        path.write_text(json.dumps({**job, **change}), encoding="utf-8")
        assert guard(h, session, workdir).run("Stop") is None


@mark.use_case("UC-HOST-002")
def test_stop_blocks_on_unhandled_reports_and_unfinished_reviews(
    h: Harness, tmp_path: Path
) -> None:
    session, workdir = worker_task(h, tmp_path)
    w = Caller("worker", session, "m1")
    h.run("question", w, task_id="T001", text="q")
    stop = guard(h, "orch-1", h.home.root).run("Stop")
    assert stop is not None and stop["decision"] == "block"
    assert guard(h, "orch-1", h.home.root, stop_hook_active=True).run("Stop") is None
    h.run(
        "review_start",
        w,
        task_id="T001",
        head="h1",
        reviewer={"session": "codex-app-server", "model": "m"},
    )
    worker_stop = guard(h, session, workdir).run("Stop")
    assert worker_stop is not None and worker_stop["decision"] == "block"
    types = [e.type for e in h.ledger.storage.read()]
    assert "worker.turn_ended" in types
    report = guard(h, session, workdir, prompt="请回传 [report] 结论").run("UserPromptSubmit")
    assert (
        report is not None and "progress_note" in report["hookSpecificOutput"]["additionalContext"]
    )


def prompt_then_stop(h: Harness, prompt: str | None, session: str = "orch-1") -> Any:
    """One orchestrator turn: the prompt that starts it (``None``: a turn the hook did not see)
    and the ``Stop`` hook that ends it."""
    if prompt is not None:
        assert guard(h, session, h.home.root, prompt=prompt).run("UserPromptSubmit") is None
    return guard(h, session, h.home.root).run("Stop")


@mark.use_case("UC-HOST-002")
@mark.use_case("UC-HOST-003")
def test_a_user_turn_does_not_end_while_tasks_wait_for_a_session(home: Home) -> None:
    # The routine session's own reminder is tested in test_routine.py, the spare pool's in
    # test_spares.py.
    h = Harness(home, {"routine": {"enabled": False}, "scheduling": NO_SPARES})
    h.register("T001")
    h.register("T002")
    h.plan("T001")
    h.plan("T002", deps=["T001"])
    with h.ledger.view() as conn:
        listed = inbox_mod.attention(conn, h.ledger.storage, h.config)["needs_prestart"]
    assert listed == [
        {"task_id": "T001", "status": "ready"},
        {"task_id": "T002", "status": "waiting_dependency", "waiting_on": ["T001"]},
    ]
    stop = prompt_then_stop(h, "执行 T001 和 T002")
    assert stop is not None and stop["decision"] == "block"
    assert "T001、T002" in stop["reason"] and "attempt_start" in stop["reason"]
    # Blocked once: the stop that follows in the same turn goes through.
    assert guard(h, "orch-1", h.home.root, stop_hook_active=True).run("Stop") is None
    # The app puts its own reminders in front of the user's words: still the user's turn.
    reminded = prompt_then_stop(h, "<system-reminder>linked sessions</system-reminder>\n继续")
    assert reminded is not None and reminded["decision"] == "block"
    # Turns that cannot create sessions are not reminded.
    for injected in (
        '<cross-session-message from="w">done</cross-session-message>',
        "<side-sessions-event>t001 ended</side-sessions-event>",
        "<scheduled-task>check</scheduled-task>",
        "<system-reminder>only a reminder</system-reminder>",
    ):
        assert prompt_then_stop(h, injected) is None
    assert prompt_then_stop(h, None) is None  # the user's mark was used up by the last stop
    # Another session reads while this one holds the lease: it could not prestart either.
    assert prompt_then_stop(h, "执行", session="orch-2") is None
    # Once both have a session, the user's turn ends normally.
    for task_id in ("T001", "T002"):
        started = h.run("attempt_start", task_id=task_id, purpose="prestart", user_turn=True)
        assert (h.home.root / "work" / task_id / "a1").is_dir()
        h.run(
            "attempt_reconcile",
            task_id=task_id,
            attempt="a1",
            generation=started["events"][0]["data"]["generation"],
            outcome="created",
            session_ref=f"w-{task_id}",
        )
    assert prompt_then_stop(h, "执行") is None


@mark.use_case("UC-HOST-003")
def test_needs_prestart_respects_the_standby_limit(home: Home) -> None:
    h = Harness(
        home,
        {
            "scheduling": {"prestart": {"enabled": True, "max_standby": 2}, **NO_SPARES},
            "routine": {"enabled": False},
        },
    )
    for task_id in ("T001", "T002", "T003"):
        h.register(task_id)
        h.plan(task_id)
    h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)

    def listed() -> list[str]:
        with h.ledger.view() as conn:
            items = inbox_mod.attention(conn, h.ledger.storage, h.config)["needs_prestart"]
        return [item["task_id"] for item in items]

    assert listed() == ["T002"]  # one place left; T001 is being created
    h.run("attempt_start", task_id="T002", purpose="prestart", user_turn=True)
    assert listed() == []
    assert prompt_then_stop(h, "执行") is None  # nothing can be prestarted now


@mark.use_case("UC-DISPATCH-001")
def test_dispatch_without_workdir_readies_the_default_directory(h: Harness) -> None:
    """Through the MCP server: the directory the dispatch recorded is the one made (T338)."""
    h.register("T001", kind="research")
    h.plan("T001")
    orchestrator = Server(h.home, {SESSION_ENV: "orch-1"}, h.home.root)
    orchestrator.machine = "m1"
    out = orchestrator.call("task_dispatch", {"task_id": "T001", "user_turn": True})
    assert out["events"][0]["data"]["workdir"] == "work/T001/a1"
    assert (h.home.root / "work" / "T001" / "a1").is_dir()
    with pytest.raises(TswError) as refused:
        orchestrator.call(
            "task_dispatch",
            {"task_id": "T001", "workdir": "work/T001/{attempt}", "user_turn": True},
        )
    assert refused.value.details["reason"] == "invalid_input"
    assert not (h.home.root / "work" / "T001" / "{attempt}").exists()


@mark.use_case("UC-DISPATCH-001")
def test_attempt_start_creates_the_execution_directory_anywhere(h: Harness, tmp_path: Path) -> None:
    h.register("T001")
    h.plan("T001")
    h.register("T002")
    h.plan("T002")
    elsewhere = tmp_path / "worktrees" / "T001"
    h.run(
        "attempt_start", task_id="T001", purpose="prestart", user_turn=True, workdir=str(elsewhere)
    )
    assert elsewhere.is_dir()
    dispatched = tmp_path / "worktrees" / "T002"
    h.run("task_dispatch", task_id="T002", workdir=str(dispatched), user_turn=True)
    assert not dispatched.exists()
    h.run("attempt_start", task_id="T002", purpose="dispatch", user_turn=True)
    assert dispatched.is_dir()
    # A directory that cannot be created is refused before anything is recorded.
    h.register("T003")
    h.plan("T003")
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(TswError) as refused:
        h.run(
            "attempt_start",
            task_id="T003",
            purpose="prestart",
            user_turn=True,
            workdir=str(blocker / "T003"),
        )
    assert refused.value.details["reason"] == "workdir_unavailable"
    assert h.query("SELECT * FROM attempts WHERE task_id = 'T003'") == []


def change(h: Harness, task_id: str, revision: int, goal: str) -> dict[str, Any]:
    out = h.run(
        "task_update",
        task_id=task_id,
        goal=goal,
        acceptance=["验收"],
        user_source=h.source(task_id, revision, "change"),
    )
    return dict(out["events"][0]["data"])


@mark.use_case("UC-DISPATCH-001")
def test_a_prestarted_session_has_a_brief_that_follows_the_requirement(
    h: Harness, tmp_path: Path
) -> None:
    h.register("T001")
    h.register("T002", goal="第一版目标")
    h.plan("T001")
    h.plan("T002", deps=["T001"])
    started = h.run("attempt_start", task_id="T002", purpose="prestart", user_turn=True)
    data = started["events"][0]["data"]
    assert (data["brief_path"], data["brief_revision"], data["read_set"]) == (
        "runs/T002/a1/brief.md",
        1,
        ["T001", "T002"],
    )
    brief = h.home.root / "runs" / "T002" / "a1" / "brief.md"
    assert "第一版目标" in brief.read_text(encoding="utf-8")
    workdir = h.home.root / "work" / "T002" / "a1"
    h.run(
        "attempt_reconcile",
        task_id="T002",
        attempt="a1",
        generation=data["generation"],
        outcome="created",
        session_ref="w-2",
    )
    server = Server(h.home, {SESSION_ENV: "w-2"}, workdir)
    who = server.call("whoami", {})
    assert (who["phase"], who["brief_path"], who["brief_revision"]) == (
        "standby",
        "runs/T002/a1/brief.md",
        1,
    )
    standby = guard(h, "w-2", workdir).run("SessionStart")
    assert standby is not None and "待命中" in standby["hookSpecificOutput"]["additionalContext"]
    # A later decision is written back at once: the standby session's brief follows.
    updated = change(h, "T002", 1, "第二版目标")
    assert updated["brief"] == {
        "attempt": "a1",
        "revision": 2,
        "path": "runs/T002/a1/brief.md",
        "session_ref": "w-2",
    }
    text = brief.read_text(encoding="utf-8")
    assert "第二版目标" in text and "revision：2" in text
    assert server.call("whoami", {})["brief_revision"] == 2
    # Dispatch renders it again from the latest revision and delivers it.
    upstream = h.dispatch("T001")
    h.finalize(upstream, "T001")
    h.submit(upstream, "T001")
    h.accept("T001")
    h.run("sync")
    assert h.status("T002") == "ready"
    h.run("task_dispatch", task_id="T002", workdir=str(workdir))
    h.run("attempt_deliver", task_id="T002")
    assert h.status("T002") == "in_progress"
    assert "第二版目标" in brief.read_text(encoding="utf-8")
    # At work: the brief follows as well and the worker is named for the orchestrator to tell.
    at_work = change(h, "T002", 2, "第三版目标")
    assert at_work["brief"]["session_ref"] == "w-2" and at_work["brief"]["revision"] == 3
    assert "第三版目标" in brief.read_text(encoding="utf-8")
    assert server.call("whoami", {})["brief_revision"] == 3


@mark.use_case("UC-DISPATCH-001")
def test_a_session_prestarted_before_briefs_gets_one_on_the_next_change(h: Harness) -> None:
    h.register("T001")
    h.plan("T001")
    # attempt.start_requested as written before prestart wrote briefs: no brief fields.
    h.ledger.commit(
        Command(
            actor=ORCH.actor(),
            input={"op": "old_prestart"},
            build=lambda _ctx: [
                EventDraft(
                    type="attempt.start_requested",
                    task_id="T001",
                    revision=1,
                    attempt="a1",
                    data={
                        "attempt": "a1",
                        "generation": 1,
                        "session_name": "t001-a1-g1",
                        "purpose": "prestart",
                        "controller": "orch-1",
                        "adapter": "claude-app",
                        "workdir": "work/T001/a1",
                    },
                )
            ],
        )
    )
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=1,
        outcome="created",
        session_ref="w-1",
    )
    assert h.query("SELECT brief_path FROM attempts")[0]["brief_path"] is None
    updated = change(h, "T001", 1, "补写的目标")
    assert updated["brief"] == {
        "attempt": "a1",
        "revision": 2,
        "path": "runs/T001/a1/brief.md",
        "read_set": ["T001"],
        "session_ref": "w-1",
    }
    row = h.query("SELECT brief_path, brief_revision, read_set FROM attempts")[0]
    assert row == {
        "brief_path": "runs/T001/a1/brief.md",
        "brief_revision": 2,
        "read_set": '["T001"]',
    }
    brief = h.home.root / "runs" / "T001" / "a1" / "brief.md"
    assert "补写的目标" in brief.read_text(encoding="utf-8")


def ack(h: Harness, sequences: list[int], session: str = "orch-1") -> Any:
    return inbox_mod.ack(
        sequences,
        actor={"role": "orchestrator", "session_id": session},
        config=h.config,
        session_id=session,
        machine="m1",
    )


@mark.use_case("UC-HOST-003")
def test_inbox_ack_and_attention(h: Harness, tmp_path: Path) -> None:
    session, _ = worker_task(h, tmp_path)
    h.run("question", Caller("worker", session, "m1"), task_id="T001", text="q")
    with h.ledger.view() as conn:
        pending = inbox_mod.inbox(conn, h.ledger.storage, h.config)
        items = inbox_mod.attention(conn, h.ledger.storage, h.config)
    assert [p["type"] for p in pending] == ["worker.question"]
    assert items["judgments"][0]["task_id"] == "T001"
    assert items["inbox"] == [{"count": 1}]
    first = [pending[0]["sequence"]]
    with pytest.raises(TswError) as no_lease:
        h.ledger.commit(ack(h, first, session="orch-2"))
    assert no_lease.value.details["reason"] == "lease_held"
    h.ledger.commit(ack(h, first))
    with h.ledger.view() as conn:
        assert inbox_mod.inbox(conn, h.ledger.storage, h.config) == []
    with pytest.raises(TswError):
        h.ledger.commit(ack(h, [1]))
    h.ledger.rebuild()
    with h.ledger.view() as conn:
        assert inbox_mod.inbox(conn, h.ledger.storage, h.config) == []


@mark.use_case("UC-HOST-003")
def test_status_page_follows_every_commit(h: Harness) -> None:
    h.register("T001", title="导出 <CSV>")
    h.register("T002")
    h.plan("T001")
    page = (h.home.root / "views" / "STATUS.html").read_text(encoding="utf-8")
    assert "导出 &lt;CSV&gt;" in page
    assert "待启动" in page
    assert "orch-1" in page
    h.run("task_cancel", task_id="T002", user_source=h.source("T002", 1, "cancel"))
    page = (h.home.root / "views" / "STATUS.html").read_text(encoding="utf-8")
    assert "已取消" in page


@mark.use_case("UC-DIRECT-004")
def test_the_dashboard_draws_planned_dependencies_after_each_commit(h: Harness) -> None:
    h.register("T001")
    h.register("T002")
    h.plan("T001")
    h.plan("T002", ["T001"])
    page = (h.home.root / "views" / "STATUS.html").read_text(encoding="utf-8")
    assert "<title>TaskSteward Dashboard</title>" in page
    node = re.search(r'<a class="fnode[^"]*" data-id="T002"[^>]*>', page)
    assert node and 'data-deps="T001"' in node.group(0)
    cells = flow_layouts(page)["live:dep,fu,ref"]["cells"]
    gc = {tid: cells[tid][0] for tid in ("T001", "T002")}
    assert gc["T002"] < gc["T001"]  # the dependency is to the right
    tiles = page.split('<section class="tiles">')[1].split("</section>")[0]
    assert "<b>0</b>" not in tiles
    # Cancelling the dependency changes its node and its tile on the next commit.
    h.run("task_cancel", task_id="T001", user_source=h.source("T001", 1, "cancel"))
    page = (h.home.root / "views" / "STATUS.html").read_text(encoding="utf-8")
    assert re.search(r'class="fnode st-cancelled[^"]*" data-id="T001"', page)
    assert re.search(r'data-tile-st="cancelled"[^>]*><b>1</b><span>已取消</span>', page)


@mark.use_case("UC-HOST-001")
def test_the_server_announces_new_tools_once_a_session_is_bound(h: Harness, tmp_path: Path) -> None:
    workdir = tmp_path / "wt" / "T001"  # created when the task is dispatched below
    server = Server(h.home, {SESSION_ENV: "w-1"}, workdir)
    listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert [t["name"] for t in listed[0]["result"]["tools"]] == ["whoami"]
    assert server.handle({"jsonrpc": "2.0", "id": 2, "method": "ping"}) == [
        {"jsonrpc": "2.0", "id": 2, "result": {}}
    ]
    worker_task(h, tmp_path)  # the orchestrator binds this session to T001/a1
    replies = server.handle({"jsonrpc": "2.0", "id": 3, "method": "ping"})
    assert replies[1] == {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    names = {
        t["name"]
        for t in server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})[0]["result"][
            "tools"
        ]
    }
    assert {"submit", "review_start"} <= names
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) == []


@mark.use_case("UC-HOST-001")
def test_a_session_starting_in_an_execution_directory_is_listed_the_worker_tools(
    h: Harness, tmp_path: Path
) -> None:
    # Clients may keep their first tool list and ignore list_changed, and the worker session is
    # created before the orchestrator can bind it: list the worker tools already, grant nothing.
    h.register("T001")
    h.plan("T001")
    workdir = tmp_path / "wt" / "T001"
    workdir.mkdir(parents=True)
    h.run("task_dispatch", task_id="T001", workdir=str(workdir), user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    server = Server(h.home, {SESSION_ENV: "w-1"}, workdir / "sub")
    listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {t["name"] for t in listed[0]["result"]["tools"]}
    assert {"whoami", "task_read", "review_run", "submit", "review_triage"} <= names
    assert "task_list" not in names
    with pytest.raises(TswError) as denied:
        server.call("task_read", {"task_id": "T001"})
    assert denied.value.to_dict()["details"]["reason"] == "not_bound"
    elsewhere = Server(h.home, {SESSION_ENV: "x-1"}, tmp_path / "elsewhere")
    other = elsewhere.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert [t["name"] for t in other[0]["result"]["tools"]] == ["whoami"]
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=started["events"][0]["data"]["generation"],
        outcome="created",
        session_ref="w-1",
        brief_delivered=True,
    )
    assert server.call("task_read", {"task_id": "T001"})["task_id"] == "T001"


@mark.use_case("UC-HOST-001")
def test_an_idle_client_hears_about_its_new_tools(h: Harness, tmp_path: Path) -> None:
    workdir = tmp_path / "wt" / "T001"
    lines: list[dict[str, Any]] = []
    listed = threading.Event()
    done = threading.Event()

    class Out:
        def write(self, text: str) -> None:
            lines.append(json.loads(text))
            if lines[-1].get("id") == 1:
                listed.set()

        def flush(self) -> None:
            pass

    def incoming() -> Iterator[str]:
        yield json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
        done.wait(slack(30))  # the client sends nothing more until it is told the list changed

    thread = threading.Thread(
        target=serve,
        args=(h.home.root,),
        kwargs={
            "stdin": incoming(),
            "stdout": Out(),
            "env": {SESSION_ENV: "w-1"},
            "cwd": workdir,
            "opener": lambda _root: h.home,  # pyright: ignore[reportUnknownLambdaType]
            "poll_seconds": 0.05,
        },
        daemon=True,
    )
    thread.start()
    assert listed.wait(slack(30))
    worker_task(h, tmp_path)  # bound while the client is idle
    deadline = time.monotonic() + slack(30)
    while time.monotonic() < deadline and len(lines) < 2:
        time.sleep(0.05)
    done.set()
    thread.join(slack(30))
    assert lines[1:] == [{"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}]


@mark.use_case("UC-HOST-001")
def test_idle_polls_do_not_read_the_ledger_until_it_changes(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server(h.home, {SESSION_ENV: "w-1"}, tmp_path / "wt" / "T001")
    server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    reads: list[int] = []
    resolve_identity = Server.identity

    def counted(self: Server) -> Any:
        reads.append(1)
        return resolve_identity(self)

    monkeypatch.setattr(Server, "identity", counted)
    # tools/list already noted the ledger's state, so idle polls do not read it again.
    assert server.list_changes() == [] and server.list_changes() == []
    assert reads == []
    worker_task(h, tmp_path)
    assert server.list_changes() == [
        {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    ]
    assert len(reads) == 1


@mark.use_case("UC-HOST-001")
def test_a_listing_and_its_ledger_marker_are_one_snapshot(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server(h.home, {SESSION_ENV: "w-1"}, tmp_path / "wt" / "T001")
    resolve_identity = Server.identity
    bound: list[bool] = []

    def binding_midway(self: Server) -> Any:
        if not bound:  # the orchestrator binds the session while the list is being built
            bound.append(True)
            worker_task(h, tmp_path)
        return resolve_identity(self)

    monkeypatch.setattr(Server, "identity", binding_midway)
    listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert "submit" in {t["name"] for t in listed[0]["result"]["tools"]}
    assert server.list_changes() == []  # the newer ledger is re-read once, same identity
    assert server.list_changes() == []


@mark.use_case("UC-HOST-001")
def test_a_failed_listing_does_not_swallow_the_next_change(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server(h.home, {SESSION_ENV: "w-1"}, tmp_path / "wt" / "T001")
    server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    worker_task(h, tmp_path)
    resolve_identity = Server.identity

    def broken(self: Server) -> Any:
        raise OSError("ledger busy")

    monkeypatch.setattr(Server, "identity", broken)
    failed = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert failed[0]["error"]["code"] == -32603
    monkeypatch.setattr(Server, "identity", resolve_identity)
    assert server.list_changes() == [
        {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    ]


@mark.use_case("UC-HOST-001")
def test_a_session_created_for_an_attempt_lists_worker_tools_before_binding(
    h: Harness, tmp_path: Path
) -> None:
    h.register("T001")
    h.plan("T001")
    workdir = tmp_path / "wt" / "T001"
    workdir.mkdir(parents=True)
    h.run("task_dispatch", task_id="T001", workdir=str(workdir), user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    # The app has created the session; the orchestrator has not bound it yet.
    server = Server(h.home, {SESSION_ENV: "w-1"}, workdir)
    listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {t["name"] for t in listed[0]["result"]["tools"]}
    assert {"whoami", "review_run", "review_triage", "review_decide", "submit"} <= names
    assert "task_dispatch" not in names
    early = server.call("whoami", {})
    assert (early["role"], early["pending"], early["task_id"]) == ("none", True, "T001")
    with pytest.raises(TswError) as waiting:
        server.call("progress_note", {"text": "x"})
    assert waiting.value.details["reason"] == "not_bound"
    context = guard(h, "w-1", workdir).run("SessionStart")
    assert context is not None and "whoami" in context["hookSpecificOutput"]["additionalContext"]
    # Bound as a prestart, the session waits: the context says standby is not a go.
    assert "standby 时是预启动的待命会话" in context["hookSpecificOutput"]["additionalContext"]
    elsewhere = Server(h.home, {SESSION_ENV: "x-1"}, tmp_path)
    assert [t["name"] for t in elsewhere.tools(elsewhere.identity())] == ["whoami"]
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=started["events"][0]["data"]["generation"],
        outcome="created",
        session_ref="w-1",
        brief_delivered=True,
    )
    assert server.call("whoami", {})["role"] == "worker"
    # Another session opened in the same directory after the binding is not a candidate.
    late = Server(h.home, {SESSION_ENV: "w-2"}, workdir)
    assert [t["name"] for t in late.tools(late.identity())] == ["whoami"]


@mark.use_case("UC-HOST-002")
def test_a_pending_session_starts_nothing_until_it_is_bound(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    h.register("T001")
    h.plan("T001")
    workdir = tmp_path / "wt" / "T001"
    workdir.mkdir(parents=True)
    h.run("task_dispatch", task_id="T001", workdir=str(workdir), user_turn=True)
    h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    for tool, tool_input in (
        ("mcp__ccd_session__start_session", {"name": "x"}),
        ("CronCreate", {"prompt": "<scheduled-task>x</scheduled-task>"}),
    ):
        decision = guard(h, "w-1", workdir, tool_name=tool, tool_input=tool_input).run("PreToolUse")
        reason = (decision or {}).get("hookSpecificOutput", {}).get("permissionDecisionReason", "")
        assert "CC-B10" in reason and "绑定" in reason
    for tool, tool_input in (
        ("Read", {"file_path": "a.py"}),
        ("Write", {"file_path": str(workdir / "a.py")}),
        ("Bash", {"command": "git status"}),
    ):
        decision = guard(h, "w-1", workdir, tool_name=tool, tool_input=tool_input)
        assert decision.run("PreToolUse") is None
    # The command line still refuses tsw's write commands to it (DN011 §1).
    monkeypatch.setenv(SESSION_ENV, "w-1")
    monkeypatch.chdir(workdir)
    assert cli_main(["--home", str(h.home.root), "task", "show", "T001", "--json"]) == 3
    assert "host_session_cli" in capsys.readouterr().err


@mark.use_case("UC-HOST-001")
def test_a_prestarted_session_is_a_worker_from_its_first_listing(
    h: Harness, tmp_path: Path
) -> None:
    h.register("T001")
    h.plan("T001")
    workdir = tmp_path / "wt" / "T001"
    workdir.mkdir(parents=True)
    started = h.run(
        "attempt_start", task_id="T001", purpose="prestart", user_turn=True, workdir=str(workdir)
    )
    server = Server(h.home, {SESSION_ENV: "w-1"}, workdir)
    listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert "submit" in {t["name"] for t in listed[0]["result"]["tools"]}
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=started["events"][0]["data"]["generation"],
        outcome="created",
        session_ref="w-1",
    )
    assert server.call("whoami", {})["phase"] == "standby"
    with pytest.raises(TswError) as moved:
        h.run("task_dispatch", task_id="T001", workdir=str(tmp_path / "other"))
    assert moved.value.details["reason"] == "workdir_mismatch"
    h.run("task_dispatch", task_id="T001", workdir=str(workdir))
    assert server.call("whoami", {})["role"] == "worker"


@mark.use_case("UC-HOST-002")
@mark.use_case("UC-ASK-001")
def test_a_workers_scheduled_prompts_must_be_tagged(h: Harness, tmp_path: Path) -> None:
    session, workdir = worker_task(h, tmp_path)
    for tool in ("CronCreate", "ScheduleWakeup"):
        plain = guard(
            h, session, workdir, tool_name=tool, tool_input={"prompt": "用户说：用方案 B"}
        )
        refused = plain.run("PreToolUse")
        assert refused is not None and "<scheduled-task>" in json.dumps(refused, ensure_ascii=False)
        tagged = guard(
            h,
            session,
            workdir,
            tool_name=tool,
            tool_input={"prompt": "<scheduled-task>检查问题是否已答复</scheduled-task>"},
        )
        assert tagged.run("PreToolUse") is None
    # The orchestrator's too: untagged, its reminder would count as the user's turn.
    own = guard(h, "orch-1", h.home.root, tool_name="CronCreate", tool_input={"prompt": "检查"})
    refused = own.run("PreToolUse")
    assert refused is not None and "<scheduled-task>" in json.dumps(refused, ensure_ascii=False)
    tagged_own = guard(
        h,
        "orch-1",
        h.home.root,
        tool_name="ScheduleWakeup",
        tool_input={"prompt": "<scheduled-task>检查待办</scheduled-task>"},
    )
    assert tagged_own.run("PreToolUse") is None


@mark.use_case("UC-HOST-004")
@pytest.mark.parametrize("link", [".claude", "settings.local.json"])
def test_clearing_old_rules_never_follows_a_link_out_of_the_directory(
    tmp_path: Path, link: str
) -> None:
    """A link may lead to a file tsw never wrote, outside the execution directory: it stays."""
    outside = tmp_path / "shared" / ".claude"
    outside.mkdir(parents=True)
    target = outside / "settings.local.json"
    rules = ["mcp__plugin_task-steward_tsw", "SendMessage", "mcp__ccd_session_mgmt__send_message"]
    target.write_text(json.dumps({"permissions": {"allow": rules}}), encoding="utf-8")
    workdir = tmp_path / "work" / "T001" / "a1"
    try:
        if link == ".claude":
            workdir.mkdir(parents=True)
            (workdir / ".claude").symlink_to(outside, target_is_directory=True)
        else:
            (workdir / ".claude").mkdir(parents=True)
            (workdir / ".claude" / "settings.local.json").symlink_to(target)
    except OSError as exc:  # pragma: no cover - Windows without the symlink privilege
        pytest.skip(f"cannot create a symbolic link here: {exc}")
    assert clear_worker_settings(workdir) is False
    assert target.is_file()


@mark.use_case("UC-HOST-004")
def test_render_removes_legacy_orchestrate_skill_and_keeps_unknown_files(home: Home) -> None:
    legacy_text = (
        "---\nname: orchestrate\n"
        'description: "TaskSteward 主会话流程"\n'
        "---\n\n# TaskSteward 主会话\n"
    )
    legacy = home.root / ".claude" / "skills" / "orchestrate"
    legacy.mkdir(parents=True)
    (legacy / "SKILL.md").write_text(legacy_text, encoding="utf-8")

    render_instructions(home)

    skill = home.root / ".claude" / "skills" / "tsw-orchestrate" / "SKILL.md"
    assert skill.is_file()
    assert skill.read_text(encoding="utf-8").startswith("---\nname: tsw-orchestrate\ndescription: ")
    assert not legacy.exists()

    # Unknown files inside the legacy directory stay intact while tsw's SKILL.md is removed.
    legacy.mkdir(parents=True)
    (legacy / "SKILL.md").write_text(legacy_text, encoding="utf-8")
    (legacy / "notes.txt").write_text("keep", encoding="utf-8")
    render_instructions(home)
    assert not (legacy / "SKILL.md").exists()
    assert (legacy / "notes.txt").read_text(encoding="utf-8") == "keep"

    # A non-tsw SKILL.md of the same name is preserved.
    (legacy / "SKILL.md").write_text(
        "---\nname: orchestrate\ndescription: User skill\n---\n# Custom\n",
        encoding="utf-8",
    )
    render_instructions(home)
    assert (legacy / "SKILL.md").is_file()


@mark.use_case("UC-HOST-004")
@mark.use_case("UC-MERGE-001")
def test_a_workers_execution_directory_gets_no_permission_rules(home: Home) -> None:
    h = Harness(
        home,
        {
            "repositories": {
                "demo": {
                    "path": "~/src/demo",
                    "repository": "o/demo",
                    "delivery": {"push": True, "create_pr": True, "merge": True},
                }
            }
        },
    )
    orchestrator = Server(h.home, {SESSION_ENV: "orch-1"}, h.home.root)
    orchestrator.machine = "m1"
    # Directories an earlier tsw readied: T002's and T004's hold exactly what tsw wrote (with
    # and without the merge rule); T003's and T005's may be the user's (more, or fewer, rules).
    worker = ["mcp__plugin_task-steward_tsw", "SendMessage", "mcp__ccd_session_mgmt__send_message"]
    earlier = {
        "T002": {"permissions": {"allow": [*worker, "Bash(gh pr merge:*)"]}},
        "T003": {"permissions": {"allow": [*worker, "Bash(ls:*)"]}},
        "T004": {"permissions": {"allow": worker}},
        "T005": {"permissions": {"allow": ["SendMessage"]}},
    }
    for task_id, content in earlier.items():
        settings = h.home.root / "work" / task_id / "a1" / ".claude" / "settings.local.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps(content), encoding="utf-8")
    kinds = {"T001": "code", "T002": "research", "T003": "design", "T004": "code", "T005": "code"}
    for task_id, kind in kinds.items():
        h.register(task_id, kind=kind)
        h.plan(task_id)
        started = orchestrator.call(
            "attempt_start", {"task_id": task_id, "purpose": "prestart", "user_turn": True}
        )
        # The folder as it is spelled on disk, for start_session's cwd.
        expected = os.path.realpath(h.home.root / "work" / task_id / "a1")
        assert started["cwd"] == expected
    # A folder with its own permission rules asks for trust again, so tsw writes none; the
    # worker's actions are allowed by the user's auto-mode rules (decision 0003).
    for task_id in ("T001", "T002", "T004"):
        assert not (h.home.root / "work" / task_id / "a1" / ".claude").exists()
    for task_id in ("T003", "T005"):
        kept = h.home.root / "work" / task_id / "a1" / ".claude" / "settings.local.json"
        assert json.loads(kept.read_text(encoding="utf-8")) == earlier[task_id]
    # Only the data directory's own settings are tsw's (CC-B2): an execution directory's are the
    # user's, like any repository's (decision 0008).
    workdir = h.home.root / "work" / "T001" / "a1"
    refused = guard(
        h,
        "orch-1",
        h.home.root,
        tool_name="Write",
        tool_input={"file_path": str(h.home.root / ".claude" / "settings.json")},
    ).run("PreToolUse")
    assert refused is not None and "settings" in json.dumps(refused, ensure_ascii=False)
    for target in (
        workdir / ".claude" / "settings.local.json",
        workdir / ".claude" / "Settings.json",
        workdir / "src" / ".claude" / "notes.md",
    ):
        edit = guard(
            h, "orch-1", h.home.root, tool_name="Write", tool_input={"file_path": str(target)}
        )
        assert edit.run("PreToolUse") is None


@mark.use_case("UC-HOST-001")
def test_default_and_home_relative_execution_directories_are_recognised(h: Harness) -> None:
    h.register("T001")
    h.plan("T001")
    h.register("T002")
    h.plan("T002")
    # A prestart without a directory creates the session in work/<task>/<attempt>.
    h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)
    default = h.home.root / "work" / "T001" / "a1"
    assert default.is_dir()  # attempt_start created it
    assert Server(h.home, {SESSION_ENV: "w-1"}, default).identity().pending
    # A dispatch may record its directory relative to the data directory.
    h.run("task_dispatch", task_id="T002", workdir="work/T002-wt", user_turn=True)
    h.run("attempt_start", task_id="T002", purpose="dispatch", user_turn=True)
    relative = h.home.root / "work" / "T002-wt"
    assert relative.is_dir()
    who = Server(h.home, {SESSION_ENV: "w-2"}, relative).identity()
    assert (who.pending, who.task_id) == (True, "T002")


@mark.use_case("UC-HOST-001")
def test_a_prestart_retry_without_a_directory_uses_the_default(h: Harness, tmp_path: Path) -> None:
    h.register("T001")
    h.plan("T001")
    first = h.run(
        "attempt_start",
        task_id="T001",
        purpose="prestart",
        user_turn=True,
        workdir=str(tmp_path / "custom"),
    )
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=first["events"][0]["data"]["generation"],
        outcome="not_created",
    )
    again = h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)
    default = h.home.root / "work" / "T001" / "a1"
    assert default.is_dir()
    assert Server(h.home, {SESSION_ENV: "w-1"}, default).identity().pending
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=again["events"][0]["data"]["generation"],
        outcome="created",
        session_ref="w-1",
    )
    h.run("task_dispatch", task_id="T001", workdir=str(default))  # same place, absolute form
    assert Server(h.home, {SESSION_ENV: "w-1"}, default).identity().role == "worker"


@mark.use_case("UC-HOST-001")
def test_relative_and_absolute_forms_name_the_same_directory(h: Harness) -> None:
    h.register("T001")
    h.plan("T001")
    started = h.run(
        "attempt_start", task_id="T001", purpose="prestart", user_turn=True, workdir="work/wt"
    )
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=started["events"][0]["data"]["generation"],
        outcome="created",
        session_ref="w-1",
    )
    h.run("task_dispatch", task_id="T001", workdir=str(h.home.root / "work" / "wt"))
