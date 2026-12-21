"""Guards of DN002 §4 against an in-memory projection."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tsw.config import load_config
from tsw.errors import TswError
from tsw.home import Home
from tsw.machine import guards
from tsw.projection import SCHEMA_SQL
from tsw.review import selection


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA_SQL)
    yield db
    db.close()


@pytest.mark.use_case("UC-REVIEW-007")
@pytest.mark.parametrize("value", [None, False, "", "disabled", {}, []])
def test_invalid_task_self_review_names_the_field(value: Any) -> None:
    with pytest.raises(TswError) as error:
        guards.task_self_review(value)
    assert error.value.details["field"] == "task.self_review"


@pytest.mark.use_case("UC-REVIEW-007")
@pytest.mark.transition("G-ACCEPT")
def test_acceptance_checks_task_override_but_not_todays_defaults() -> None:
    inherited = {"self_review": None}
    assert guards.submitted_review(inherited, {}) == {"mode": "required"}
    off = {"mode": "off", "source": "repositories.my.repo.self_review"}
    assert guards.submitted_review(inherited, {"review": off}) == off
    for override, recorded in (
        ("required", {"mode": "off", "source": "task"}),
        ("off", off),
        ("off", None),
        (None, {"mode": "off", "source": "task"}),
        (None, {"mode": "off"}),
    ):
        with pytest.raises(TswError) as error:
            guards.submitted_review({"self_review": override}, {"review": recorded})
        assert error.value.details["check"] == "self_review"


def _task(db: sqlite3.Connection, task_id: str, status: str, **extra: Any) -> None:
    values: dict[str, Any] = {
        "task_id": task_id,
        "title": "t",
        "repo": "demo",
        "kind": "code",
        "status": status,
        "revision": 1,
        "version": 1,
        "spec_path": "todo/x.md",
        "spec_sha256": "x",
        "registered_seq": 1,
        "last_activity": "t",
        "source_seq": 1,
        "goal": "g",
        "acceptance": '["a"]',
    }
    values.update(extra)
    cols = ", ".join(values)
    db.execute(
        f"INSERT INTO tasks({cols}) VALUES({', '.join('?' for _ in values)})",
        tuple(values.values()),
    )


def _reason(call: Any) -> str:
    with pytest.raises(TswError) as info:
        call()
    return str(info.value.details["reason"])


def _config(home: Home, **settings: Any) -> Any:
    base: dict[str, Any] = {"version": 1, "repositories": {"demo": {"aliases": ["d"]}}}
    base.update(settings)
    home.path("config/task-steward.json").write_text(json.dumps(base), encoding="utf-8")
    return load_config(home).require_valid()


@pytest.mark.transition("G-PLAN")
def test_g_plan(conn: sqlite3.Connection, home: Home) -> None:
    config = _config(home)
    _task(conn, "T001", "intake", repo="d")
    row = dict(conn.execute("SELECT * FROM tasks").fetchone())
    assert guards.g_plan(row, config) == "demo"
    assert _reason(lambda: guards.g_plan({**row, "repo": "nope"}, config)) == "g_plan"
    assert _reason(lambda: guards.g_plan({**row, "acceptance": "[]"}, config)) == "g_plan"
    assert _reason(lambda: guards.g_plan({**row, "kind": "ops"}, config)) == "g_plan"


@pytest.mark.transition("G-DEP")
@pytest.mark.parametrize(
    ("upstream", "reason"),
    [
        ({"status": "in_progress"}, "not_done"),
        ({"status": "cancelled"}, "cancelled"),
        ({"status": "archived", "previous_status": "cancelled"}, "cancelled"),
        ({"status": "done", "revision": 2}, "revision_changed"),
        ({"status": "done", "stale": 1}, "stale"),
        ({"status": "done"}, None),
        ({"status": "accepted"}, None),
        ({"status": "archived", "previous_status": "accepted"}, None),
    ],
)
def test_g_dep(conn: sqlite3.Connection, upstream: dict[str, Any], reason: str | None) -> None:
    _task(conn, "T001", **{"status": "done", **upstream})
    _task(conn, "T002", "ready")
    conn.execute("INSERT INTO dependencies VALUES('T002', 'T001', 1, 'explicit', 'r')")
    problems = guards.dependency_problems(conn, "T002")
    assert [p["reason"] for p in problems] == ([reason] if reason else [])


@pytest.mark.transition("G-SLOT")
def test_g_slot(conn: sqlite3.Connection, home: Home) -> None:
    config = _config(home, scheduling={"max_workers": 2})
    _task(conn, "T001", "in_progress")
    _task(conn, "T002", "paused")
    guards.g_slot(conn, config)
    _task(conn, "T003", "waiting_user")
    assert _reason(lambda: guards.g_slot(conn, config)) == "g_slot"


@pytest.mark.use_case("UC-DISPATCH-003")
@pytest.mark.transition("G-CAP")
def test_g_cap(conn: sqlite3.Connection, home: Home) -> None:
    config = _config(
        home,
        repositories={
            "demo": {"aliases": ["d"]},
            "lib": {"scheduling": {"max_code_tasks": 1}},
            "wide": {"scheduling": {"max_code_tasks": 3}},
        },
    )

    def row(task_id: str) -> Any:
        return conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()

    # demo has no cap set: 2. An alias counts as the repository it names.
    _task(conn, "T001", "in_progress", registered_seq=1)
    _task(conn, "T002", "waiting_user", repo="d", registered_seq=2)
    _task(conn, "T003", "ready", registered_seq=3)
    assert _reason(lambda: guards.g_cap(conn, config, row("T003"))) == "code_cap"
    (full,) = guards.code_cap_problems(conn, config, row("T003"))
    assert full == {
        "repo": "demo",
        "max_code_tasks": 2,
        "source": "default",
        "used": 2,
        "holders": ["T001", "T002"],
    }
    # Only dispatching, in_progress and waiting_user code tasks hold a place.
    conn.execute("UPDATE tasks SET status = 'verifying' WHERE task_id = 'T002'")
    for status in ("paused", "done", "ready", "waiting_dependency"):
        _task(conn, f"T0{status[:2]}", status, registered_seq=4)
    _task(conn, "T010", "in_progress", kind="research", registered_seq=5)
    _task(conn, "T011", "dispatching", kind="design", registered_seq=6)
    guards.g_cap(conn, config, row("T003"))
    conn.execute("UPDATE tasks SET status = 'dispatching' WHERE task_id = 'T002'")
    assert _reason(lambda: guards.g_cap(conn, config, row("T003"))) == "code_cap"
    # Research and design tasks are not capped.
    _task(conn, "T012", "ready", kind="research", registered_seq=7)
    _task(conn, "T013", "ready", kind="design", registered_seq=8)
    guards.g_cap(conn, config, row("T012"))
    guards.g_cap(conn, config, row("T013"))
    # A configured cap, smaller or larger; an extra repository takes a place in it too.
    _task(conn, "T020", "in_progress", repo="wide", extra_repos='["lib"]', registered_seq=9)
    _task(conn, "T021", "ready", repo="lib", registered_seq=10)
    _task(conn, "T022", "ready", repo="wide", registered_seq=11)
    assert _reason(lambda: guards.g_cap(conn, config, row("T021"))) == "code_cap"
    assert guards.code_cap_problems(conn, config, row("T021"))[0]["holders"] == ["T020"]
    guards.g_cap(conn, config, row("T022"))  # wide: 1 of 3
    # A task with an extra repository needs a place in each.
    _task(conn, "T023", "ready", repo="wide", extra_repos='["demo"]', registered_seq=12)
    problems = guards.code_cap_problems(conn, config, row("T023"))
    assert [p["repo"] for p in problems] == ["demo"]
    # The places held, read once (as attention does), give the same answer for every task.
    holders = guards.code_cap_holders(conn, config)
    assert holders == {"demo": ["T001", "T002"], "wide": ["T020"], "lib": ["T020"]}
    for task_id in ("T003", "T012", "T021", "T022", "T023"):
        assert guards.code_cap_problems(conn, config, row(task_id), holders) == (
            guards.code_cap_problems(conn, config, row(task_id))
        )


@pytest.mark.transition("G-RES")
def test_g_res(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO resource_claims VALUES('db', 'T001', 'held')")
    conn.execute("INSERT INTO resource_claims VALUES('cache', 'T001', 'released')")
    assert _reason(lambda: guards.g_res(conn, "T002", ["db"])) == "g_res"
    guards.g_res(conn, "T001", ["db"])  # the holder may continue to use its own claim
    guards.g_res(conn, "T002", ["cache"])


@pytest.mark.transition("G-WINDOW")
def test_g_window(home: Home) -> None:
    config = _config(home)
    assert _reason(lambda: guards.g_window(config, user_turn=False)) == "g_window"
    guards.g_window(config, user_turn=True)


@pytest.mark.transition("G-ONE-ATTEMPT")
@pytest.mark.parametrize("phase", ["standby", "starting", "live", "stopped"])
def test_g_one_attempt(conn: sqlite3.Connection, phase: str) -> None:
    conn.execute("INSERT INTO attempts(task_id, attempt, phase) VALUES('T001', 'a1', ?)", (phase,))
    assert _reason(lambda: guards.g_one_attempt(conn, "T001")) == "g_one_attempt"
    guards.g_one_attempt(conn, "T001", allowed="a1")


@pytest.mark.transition("G-PAUSE")
def test_g_pause() -> None:
    complete = {
        "category": "external",
        "owner": "用户",
        "next_action": "等",
        "resume_condition": "审批",
    }
    guards.g_pause(complete)
    assert _reason(lambda: guards.g_pause({**complete, "owner": " "})) == "g_pause"
    assert _reason(lambda: guards.g_pause({**complete, "category": "whatever"})) == "g_pause"


SOURCE = {
    "channel": "main-session",
    "principal": "owner",
    "message_ref": "m",
    "text": "好",
    "target": ["T001", 1, "accept"],
}


@pytest.mark.transition("G-USER")
@pytest.mark.parametrize(
    "change",
    [
        {"text": ""},
        {"channel": "worker"},
        {"target": ["T001", 2, "accept"]},
        {"target": ["T001", 1, "reject"]},
    ],
)
def test_g_user_rejects_incomplete_or_mismatched_sources(change: dict[str, Any]) -> None:
    guards.g_user(SOURCE, task_id="T001", revision=1, kind="accept")
    assert (
        _reason(
            lambda: guards.g_user({**SOURCE, **change}, task_id="T001", revision=1, kind="accept")
        )
        == "g_user"
    )


@pytest.mark.use_case("UC-DIRECT-001")
@pytest.mark.transition("G-USER")
def test_g_user_keeps_the_direct_channels_to_the_user_caller() -> None:
    direct = {**SOURCE, "channel": "user-cli"}
    for channel in ("user-cli", "status-app"):
        source: dict[str, Any] = {**SOURCE, "channel": channel}
        assert guards.g_user(source, task_id="T001", revision=1, kind="accept", role="user")

        def as_orchestrator(given: dict[str, Any] = source) -> Any:
            return guards.g_user(given, task_id="T001", revision=1, kind="accept")

        assert _reason(as_orchestrator) == "g_user"
    assert (
        _reason(
            lambda: guards.g_user(SOURCE, task_id="T001", revision=1, kind="accept", role="user")
        )
        == "g_user"
    )
    assert (
        _reason(
            lambda: guards.g_user(direct, task_id="T001", revision=2, kind="accept", role="user")
        )
        == "g_user"
    )


@pytest.mark.transition("G-ACCEPT")
def test_g_accept_items() -> None:
    expected = ["功能可用", "测试通过"]
    done = [{"item": "功能可用", "status": "done", "evidence": "截图"}]
    replaced = {
        "item": "测试通过",
        "status": "replaced_by_user",
        "user_source": {**SOURCE, "target": ["T001", 1, "replace"]},
    }
    checked = guards.g_accept_items(expected, [*done, replaced], task_id="T001", revision=1)
    assert [c["status"] for c in checked] == ["done", "replaced_by_user"]
    assert (
        _reason(lambda: guards.g_accept_items(expected, done, task_id="T001", revision=1))
        == "g_accept"
    )
    no_evidence = [{"item": i, "status": "done", "evidence": ""} for i in expected]
    assert (
        _reason(lambda: guards.g_accept_items(expected, no_evidence, task_id="T001", revision=1))
        == "g_accept"
    )
    bad_source = [done[0], {**replaced, "user_source": SOURCE}]
    assert (
        _reason(lambda: guards.g_accept_items(expected, bad_source, task_id="T001", revision=1))
        == "g_user"
    )


@pytest.mark.use_case("UC-REVIEW-006")
@pytest.mark.parametrize(
    "invalid",
    [
        None,
        [],
        {"session": "claude-app"},
        {"session": "codex-exec"},
        {"session": "claude-headless", "model": "gpt-6-astra"},
        {"model": "--not-a-model"},
        {"model": ""},
        {"effort": "extreme"},
        {"effort": True},
        {"self_review": "off"},
        {"executable": "other"},
        {"fallback_session": "copilot-cli"},
    ],
)
def test_invalid_task_reviewer(home: Home, invalid: Any) -> None:
    config = _config(home)
    with pytest.raises(TswError):
        selection.validate(config, invalid)


@pytest.mark.use_case("UC-REVIEW-006")
def test_task_reviewer_must_be_loaded_and_cannot_expand_its_scope(home: Home) -> None:
    config = _config(home, plugins={"sessions": ["claude-app", "codex-app-server", "codex-exec"]})
    with pytest.raises(TswError, match=r"plugins\.sessions"):
        selection.validate(config, {"session": "copilot-cli"})
    row = {"reviewer": '{"effort":"high"}'}
    for request in (
        {"session": "codex-exec"},
        {"session": "codex-app-server", "effort": "low"},
        {"session": "codex-app-server", "model": "another"},
    ):
        with pytest.raises(TswError, match="配置不符"):
            selection.start(config, row, request)
    chosen = selection.start(config, row, {"session": "codex-app-server"})
    assert chosen["allowed_sessions"] == ["codex-app-server"]
    assert chosen["effort"] == "high"


@pytest.mark.use_case("UC-REVIEW-006")
def test_default_round_cannot_change_the_model_or_effort(home: Home) -> None:
    config = _config(home)
    row = {"reviewer": "{}"}
    for session in ("codex-app-server", "codex-exec"):
        for change in ({"model": "another"}, {"model": 42}, {"effort": "low"}):
            with pytest.raises(TswError, match="配置不符"):
                selection.start(config, row, {"session": session, **change})
        selected = selection.start(config, row, {"session": session})
        assert selected["session"] == session and selected["model"] == "gpt-6-astra"
    with pytest.raises(TswError, match=r"^reviewer\.model:"):
        selection.validate(config, {"session": "claude-headless"})
    incompatible = _config(home, roles={"reviewer": {"fallback_session": "claude-headless"}})
    with pytest.raises(TswError, match="Claude"):
        selection.start(incompatible, row, {"session": "claude-headless"})


@pytest.mark.use_case("UC-REVIEW-006")
@pytest.mark.transition("G-SUBMIT")
def test_g_submit(conn: sqlite3.Connection, home: Home, tmp_path: Path) -> None:
    config = _config(home)
    _task(conn, "T001", "in_progress", cycle=1)
    row = dict(conn.execute("SELECT * FROM tasks").fetchone())
    assert (
        _reason(lambda: guards.g_submit(conn, config, row, "a1", "h2")) == "g_submit"
    )  # no review
    conn.execute(
        "INSERT INTO review_cycles(task_id, attempt, cycle, rounds, last_round, "
        "last_reviewed_head, last_decision) VALUES('T001', 'a1', 1, 1, 1, 'h1', 'finalize')"
    )
    conn.execute(
        "INSERT INTO review_rounds VALUES('T001', 'a1', 1, 1, 'h1', ?, 'pass', 'h1', 'finalize', "
        "NULL)",
        (json.dumps({"session": "codex-app-server"}),),
    )
    assert (
        _reason(lambda: guards.g_submit(conn, config, row, "a1", "h2")) == "g_submit"
    )  # head moved
    assert guards.g_submit(conn, config, row, "a1", "h1")["rounds"] == [1]
    conn.execute(
        "INSERT INTO findings(task_id, attempt, round, finding_id, cycle, severity, blocking, "
        "action) VALUES('T001', 'a1', 1, 'F1', 1, 'high', 1, 'fix')"
    )
    assert (
        _reason(lambda: guards.g_submit(conn, config, row, "a1", "h1")) == "g_submit"
    )  # fix not verified
    conn.execute("UPDATE findings SET verification = 'test ok'")
    guards.g_submit(conn, config, row, "a1", "h1")
    changed = _config(home, roles={"reviewer": {"session": "copilot-cli"}})
    assert guards.g_submit(conn, changed, row, "a1", "h1")["rounds"] == [1]
    row["reviewer"] = '{"effort":"high"}'
    with pytest.raises(TswError, match="没有由配置"):
        guards.g_submit(conn, changed, row, "a1", "h1")  # no snapshot on a legacy round
    evidence = {"session": "codex-app-server", "allowed_sessions": ["codex-app-server"]}
    for extra in ({"effort": "low"}, {"effort": "high", "allowed_sessions": ["copilot-cli"]}):
        conn.execute("UPDATE review_rounds SET reviewer = ?", (json.dumps({**evidence, **extra}),))
        with pytest.raises(TswError, match="没有由配置"):
            guards.g_submit(conn, changed, row, "a1", "h1")
    row["reviewer"] = "{}"
    conn.execute("UPDATE review_rounds SET reviewer = ?", (json.dumps({"session": "claude-app"}),))
    assert (
        _reason(lambda: guards.g_submit(conn, config, row, "a1", "h1")) == "g_submit"
    )  # not the reviewer


class _Recorded:
    """A recorded ``input.session_message`` as the ledger yields it (sequence and revision)."""

    def __init__(self, sequence: int, revision: int) -> None:
        self.sequence = sequence
        self.revision = revision


def _message(db: sqlite3.Connection, message_id: str, session: str, sequence: int) -> None:
    db.execute(
        "INSERT INTO session_messages(message_id, task_id, request_id, session_ref, text, "
        "sequence) VALUES(?, 'T001', '', ?, ?, ?)",
        (message_id, session, f"原话 {message_id}", sequence),
    )


@pytest.mark.use_case("UC-CHANGE-001")
@pytest.mark.transition("G-CHANGE")
def test_g_change_builds_the_source_from_the_recorded_words(conn: sqlite3.Connection) -> None:
    _task(conn, "T001", "done", revision=2)
    _message(conn, "M-T001-1", "w-1", 5)
    _message(conn, "M-T001-2", "w-1", 9)
    ledger = {5: _Recorded(5, 2), 9: _Recorded(9, 2)}

    def events(sequence: int) -> list[_Recorded]:
        return [ledger[sequence]] if sequence in ledger else []

    source = guards.g_change(
        conn,
        events,
        task_id="T001",
        revision=2,
        session_ref="w-1",
        message_ids=["M-T001-1", "M-T001-2", "M-T001-1"],
    )
    assert source == {
        "channel": "in-session",
        "principal": "session-owner",
        "message_ref": "M-T001-1,M-T001-2",
        "text": "原话 M-T001-1\n\n原话 M-T001-2",
        "request_id": None,
        "target": ["T001", 2, "change"],
    }


@pytest.mark.use_case("UC-CHANGE-001")
@pytest.mark.transition("G-CHANGE")
@pytest.mark.parametrize(
    ("message_ids", "session", "check"),
    [
        ([], "w-1", None),  # no message: the worker's own words are not a source
        (["M-T001-9"], "w-1", "message"),  # not recorded by the host
        (["M-T001-1"], "w-2", "message"),  # recorded in another session
        (["M-T001-1"], None, "message"),  # no session to compare
        (["M-T001-3"], "w-1", "revision"),  # recorded under an earlier revision
    ],
)
def test_g_change_rejects_what_the_user_did_not_type_in_this_session(
    conn: sqlite3.Connection, message_ids: list[str], session: str | None, check: str | None
) -> None:
    _task(conn, "T001", "in_progress", revision=2)
    _message(conn, "M-T001-1", "w-1", 5)
    _message(conn, "M-T001-3", "w-1", 3)
    ledger = {5: _Recorded(5, 2), 3: _Recorded(3, 1)}
    with pytest.raises(TswError) as info:
        guards.g_change(
            conn,
            lambda sequence: [ledger[sequence]] if sequence in ledger else [],
            task_id="T001",
            revision=2,
            session_ref=session,
            message_ids=message_ids,
        )
    assert info.value.details["reason"] == "g_change"
    assert info.value.details.get("check") == check


@pytest.mark.transition("G-SUBMIT")
@pytest.mark.use_case("UC-MULTIREPO-002")
def test_g_extra_merges_compares_the_merged_head_with_the_last_reviewed_one(home: Home) -> None:
    """DN039 §2 (T387): an extra repository's merged head is the HEAD the last review round
    recorded for it; nothing to compare when self-review is off or the round predates T387."""
    config = _config(
        home,
        repositories={
            "demo": {"aliases": ["d"]},
            "deck": {
                "repository": "example/deck",
                "delivery": {"push": True, "create_pr": True, "merge": True},
            },
        },
    )
    row = {"repo": "demo", "extra_repos": '["deck"]'}
    merge = {
        "repo": "deck",
        "pr": "https://github.com/example/deck/pull/4",
        "merge_commit": "m2",
        "merged_head": "d1",
        "ci": {"commit": "m2", "conclusion": "success", "url": "https://example.com/runs/8"},
        "live": "不需要",
    }
    assert guards.g_extra_merges(config, row, [merge], {"deck": "d1"})[0]["merged_head"] == "d1"
    assert guards.g_extra_merges(config, row, [merge], None)[0]["merged_head"] == "d1"
    for reviewed in ({"deck": "d0"}, {}):
        with pytest.raises(TswError) as info:
            guards.g_extra_merges(config, row, [merge], reviewed)
        assert info.value.details["check"] == "extra_merged_head"
        assert info.value.details["reviewed_head"] == reviewed.get("deck")
