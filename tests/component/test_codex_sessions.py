"""The ``codex-app-server`` worker adapter on a real data directory (CX006 §5, §7).

``session_launch``, ``session_send`` and ``session_apply`` run in process against the real
ledger, with the stand-in ``codex`` (``tests/fixtures/fake_codex.py``) first on ``PATH``: thread
creation through ``codex app-server``, the detached ``codex exec resume`` turn, ``codex queue``
for a thread the app holds. The order and the recovery are what is tested: the recovery file is
written before the first turn, a retry continues instead of starting another thread, a thread
whose launch left no record is found by its folder and correlation tag, a refused first turn
closes the generation.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.codex_harness import FakeCodex, codex_harness, wait_done
from tests.machine_harness import MACHINE, ORCH, Harness
from tests.support import child_env
from tsw import lease
from tsw.errors import ErrorCode, TswError
from tsw.home import Home
from tsw.host import session_messages
from tsw.host.codex_sessions import LAUNCH_DIR, SECTION_FILE, CodexSessions
from tsw.host.guard import Guard, host_env
from tsw.host.identity import Identity
from tsw.ledger import Ledger
from tsw.machine.base import Caller

pytestmark = pytest.mark.use_case("UC-CODEX-004")


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeCodex:
    codex = FakeCodex(tmp_path / "fake-codex")
    for key, value in codex.env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PATH", codex.path(os.environ["PATH"]))
    return codex


@pytest.fixture
def h(home: Home) -> Harness:
    return codex_harness(home)


def sessions(h: Harness, caller: Caller = ORCH, accept: float = 30) -> CodexSessions:
    return CodexSessions(
        h.home, h.ledger, h.config, caller, dict(os.environ), accept_seconds=accept
    )


def started(h: Harness, task_id: str = "T001", purpose: str = "dispatch") -> dict[str, Any]:
    h.register(task_id)
    h.plan(task_id)
    if purpose == "dispatch":
        h.run("task_dispatch", task_id=task_id, user_turn=True)
    out = h.run("attempt_start", task_id=task_id, purpose=purpose, user_turn=True)
    data = out["events"][0]["data"]
    return {"task_id": task_id, "attempt": data["attempt"], "generation": data["generation"]}


def hook(h: Harness, event: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """A Codex hook (``tsw guard <event> --host codex``) on the harness's machine."""
    g = Guard(h.home, host_env(dict(os.environ), payload, "codex"), payload)
    g.machine = MACHINE
    g.ledger = Ledger(h.home, clock=h.clock, machine=MACHINE)
    return g.run(event)


def attempt_row(h: Harness, task_id: str = "T001") -> dict[str, Any]:
    return h.query("SELECT * FROM attempts WHERE task_id = ?", task_id)[-1]


def test_a_dispatch_starts_names_groups_and_binds_the_worker_thread(
    h: Harness, fake: FakeCodex
) -> None:
    args = started(h)
    out = sessions(h).launch(args)
    assert out["outcome"] == "launched" and out["recorded"] == "attempt.bound"
    thread = out["thread_id"]
    row = attempt_row(h)
    assert (row["phase"], row["session_ref"]) == ("live", thread)
    # thread/start: the attempt's folder, the worker's model, unsandboxed and never asking
    # (auto, CX006 §4.4), and no per-thread MCP: the plugin's server serves every client.
    start = fake.requests("thread/start")[0]
    assert start["cwd"] == os.path.realpath(h.home.root / "work" / "T001" / "a1")
    assert (start["model"], start["sandbox"], start["approvalPolicy"]) == (
        "gpt-6-astra",
        "danger-full-access",
        "never",
    )
    assert "config" not in start
    assert fake.requests("thread/name/set")[0] == {"threadId": thread, "name": out["title"]}
    section = json.loads((h.home.root / SECTION_FILE).read_text(encoding="utf-8"))
    assert section["name"] == f"TaskSteward · {h.home.root.name}"
    assert fake.requests("thread/section/move")[0] == {
        "threadId": thread,
        "sectionId": section["id"],
    }
    # The first turn: codex exec resume, the prompt on stdin, starting with the correlation tag.
    wait_done(h.home)
    turn = fake.execs()[0]
    assert turn["argv"][:4] == ["exec", "resume", thread, "--json"]
    assert 'sandbox_mode="danger-full-access"' in turn["argv"]
    assert 'approval_policy="never"' in turn["argv"]
    assert 'model_reasoning_effort="low"' in turn["argv"]
    assert turn["argv"][-1] == "-"
    assert turn["stdin"].startswith(f"tsw-session: {row['session_name']}\n")
    assert "先调用 whoami，再按任务书 runs/T001/a1/brief.md 执行。" in turn["stdin"]
    bound = h.query("SELECT receipt FROM attempts WHERE task_id = 'T001'")[-1]
    assert json.loads(bound["receipt"])["via"] == "exec"


def test_the_recovery_file_is_written_before_the_first_turn(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§5.1 step 4: whatever runs the thread comes after its id is on disk."""
    from tsw.host import codex_sessions  # noqa: PLC0415

    args = started(h)
    seen: list[dict[str, Any]] = []
    real = codex_sessions.start_turn

    def spy(thread_id: str, prompt: str, **kw: Any) -> Any:
        files = list((h.home.root / LAUNCH_DIR).glob("*.json"))
        seen.extend(json.loads(f.read_text(encoding="utf-8")) for f in files)
        return real(thread_id, prompt, **kw)

    monkeypatch.setattr(codex_sessions, "start_turn", spy)
    out = sessions(h).launch(args)
    assert [r["thread_id"] for r in seen] == [out["thread_id"]]
    assert seen[0]["generation"] == args["generation"]
    # Where the turn writes is recorded too, before it starts (review r1 F1); not yet accepted.
    assert seen[0]["turn"]["accepted"] is False and seen[0]["turn"]["log"].endswith(".jsonl")


def test_a_retry_continues_and_never_starts_another_thread(h: Harness, fake: FakeCodex) -> None:
    args = started(h)
    first = sessions(h).launch(args)
    again = sessions(h).launch(args)
    assert again["outcome"] == "already" and again["thread_id"] == first["thread_id"]
    assert len(fake.requests("thread/start")) == 1
    wait_done(h.home)
    assert len(fake.execs()) == 1


def test_a_thread_recorded_before_its_turn_is_continued(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The result was unknown after the recovery file and before the turn: the retry runs the
    turn on the recorded thread instead of creating one."""
    from tsw.host import codex_sessions  # noqa: PLC0415

    args = started(h)

    def lost(*_: Any, **__: Any) -> Any:
        raise TimeoutError("the main session was interrupted")

    real = codex_sessions.start_turn
    monkeypatch.setattr(codex_sessions, "start_turn", lost)
    with pytest.raises(TimeoutError):
        sessions(h).launch(args)
    monkeypatch.setattr(codex_sessions, "start_turn", real)
    out = sessions(h).launch(args)
    assert out["outcome"] == "launched"
    assert len(fake.requests("thread/start")) == 1
    assert attempt_row(h)["session_ref"] == out["thread_id"]


def test_an_unrecorded_thread_that_ran_is_bound_by_its_tag(h: Harness, fake: FakeCodex) -> None:
    """§5.3 step 2: no recovery file, the thread ran its first turn: it is found by its folder
    and the first line of its first message, and bound without another turn."""
    args = started(h)
    row = attempt_row(h)
    cwd = os.path.realpath(h.home.root / "work" / "T001" / "a1")
    state = {
        "started": 7,
        "sections": [],
        "threads": {
            "thread-7": {
                "name": "T001 任务 T001",
                "cwd": cwd,
                "preview": f"tsw-session: {row['session_name']}\n\n# TaskSteward worker",
                "archived": False,
            },
            "thread-other": {
                "name": "x",
                "cwd": cwd,
                "preview": f"tsw-session: {row['session_name']}9\n",
                "archived": False,
            },
        },
    }
    fake.state.write_text(json.dumps(state), encoding="utf-8")
    out = sessions(h).launch(args)
    assert out["thread_id"] == "thread-7" and out["recorded"] == "attempt.bound"
    assert not fake.requests("thread/start") and not fake.execs()
    assert fake.requests("thread/list")[0] == {"cwd": cwd}


def test_a_thread_the_app_holds_gets_the_turn_through_the_queue(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_EXEC", "writer")
    args = started(h)
    out = sessions(h).launch(args)
    assert out["recorded"] == "attempt.bound" and out["turn"]["via"] == "queue"
    queued = fake.queued()[0]["argv"]
    assert queued[:4] == ["queue", "--thread", out["thread_id"], "--message"]
    assert queued[4].startswith("tsw-session: ")


def test_a_refused_first_turn_closes_the_generation(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_EXEC", "reject")
    args = started(h)
    out = sessions(h).launch(args)
    assert out["outcome"] == "not_created" and out["reason"] == "exited"
    assert "model is not available" in out["output"]
    types = [e["type"] for e in out["events"]]
    assert types == ["attempt.not_created", "attempt.dispatch_abandoned"]
    assert not list((h.home.root / LAUNCH_DIR).glob("*.json"))
    assert h.status("T001") == "ready"


def test_a_running_turn_that_never_starts_is_unknown(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex ran for the delivery (its runner holds the claim) but no turn started in time: the
    outcome is unknown, the recovery file stays and the generation is not closed (r2 F8)."""
    monkeypatch.setenv("FAKE_CODEX_EXEC", "hang")
    args = started(h)
    out = sessions(h, accept=3).launch(args)
    assert (out["outcome"], out["reason"]) == ("unknown", "unsettled")
    assert attempt_row(h)["phase"] == "starting"
    assert list((h.home.root / LAUNCH_DIR).glob("*.json"))


def lost_runners(lost: Path, timeout: float = 30) -> list[str]:
    """The process ids a delivery's losing runners wrote, once one has been written whole."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            text = lost.read_text(encoding="utf-8")
        except OSError:
            text = ""
        if text.endswith(chr(10)):
            return text.split()
        time.sleep(0.1)
    raise AssertionError("no runner gave the delivery up in time")


def test_a_delivery_no_runner_claimed_in_time_is_given_up(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """r2 F8: no runner claimed the delivery before the deadline: tsw voids the claim, so the
    late runner runs nothing, and the generation is closed (not_created)."""
    monkeypatch.setenv("TSW_TEST_FAULTS", "codex_turn.slow_claim")
    monkeypatch.setenv("TSW_TEST_CLAIM_DELAY", "4")
    args = started(h)
    out = sessions(h, accept=1).launch(args)
    assert (out["outcome"], out["reason"]) == ("not_created", "timeout")
    lost = next((h.home.root / "cache" / "codex-turns").rglob("*.claim")).with_suffix(".lost")
    assert len(lost_runners(lost)) == 1
    assert fake.execs() == []


def test_a_slow_runner_and_the_retrys_runner_run_codex_once(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """r2 F8, fault injection: the parent started the runner and was interrupted before any
    evidence; the runner is slow to claim. The retry starts a runner for the same delivery: one
    of the two claims it and runs Codex, the other runs nothing."""
    from tsw.host import codex_threads  # noqa: PLC0415

    monkeypatch.setenv("TSW_TEST_FAULTS", "codex_turn.slow_claim")
    monkeypatch.setenv("TSW_TEST_CLAIM_DELAY", "3")
    args = started(h)
    real = codex_threads.wait_state

    def interrupted(*_: Any, **__: Any) -> str:
        raise SystemExit("tsw stopped right after starting the runner")

    monkeypatch.setattr(codex_threads, "wait_state", interrupted)
    with pytest.raises(SystemExit):
        sessions(h).launch(args)
    record = json.loads(next((h.home.root / LAUNCH_DIR).glob("*.json")).read_text("utf-8"))
    assert record["turn"]["delivery"] == Path(record["turn"]["log"]).stem
    monkeypatch.setattr(codex_threads, "wait_state", real)
    out = sessions(h).launch(args)
    assert out["recorded"] == "attempt.bound"
    again = json.loads(next((h.home.root / LAUNCH_DIR).glob("*.json")).read_text("utf-8"))
    assert again["turn"]["log"] == record["turn"]["log"]  # the same delivery, not a new one
    files = list((h.home.root / "cache" / "codex-turns").rglob("*.jsonl"))
    assert len(files) == 1
    lost = files[0].with_suffix(".lost")
    wait_done(h.home)
    assert len(lost_runners(lost)) == 1  # the other runner ran nothing
    assert len(fake.execs()) == 1


def test_a_prestart_runs_the_standby_turn_and_records_it(h: Harness, fake: FakeCodex) -> None:
    args = started(h, purpose="prestart")
    out = sessions(h).launch(args)
    assert out["recorded"] == "attempt.prestarted"
    assert attempt_row(h)["phase"] == "standby"
    wait_done(h.home)
    assert "预启动待命会话" in fake.execs()[0]["stdin"]
    assert fake.requests("thread/name/set")[0]["name"].startswith("[待命] ")


def test_only_a_codex_data_directory_launches(home: Home, fake: FakeCodex) -> None:
    claude = Harness(home)
    claude.register("T001")
    claude.plan("T001")
    with pytest.raises(TswError) as raised:
        sessions(claude).launch({"task_id": "T001", "attempt": "a1", "generation": 1})
    assert raised.value.code is ErrorCode.UNSUPPORTED


@pytest.mark.use_case("UC-CODEX-003")
def test_session_send_marks_the_message_and_the_hook_knows_it(h: Harness, fake: FakeCodex) -> None:
    """§5.4: a worker wakes the main session holding the lease; the message carries tsw's
    marker and a record, so the main session's hook does not take it for the user's words."""
    args = started(h)
    launched = sessions(h).launch(args)
    wait_done(h.home)
    worker = Caller(role="worker", session_id=launched["thread_id"], machine=MACHINE)
    who = Identity(role="worker", session_id=launched["thread_id"], cwd=h.home.root)
    with pytest.raises(TswError) as raised:
        sessions(h, worker).send(who, {"to": "someone-else", "message": "hi"})
    assert raised.value.details["reason"] == "recipient_denied"
    out = sessions(h, worker).send(who, {"to": "orch-1", "message": "TaskSteward 回传"})
    assert out["delivered"] == "accepted"
    wait_done(h.home, count=2)
    text = fake.execs()[-1]["stdin"]
    assert text.startswith(f'<tsw-session-message id="{out["id"]}" from="{who.session_id}">\n')
    assert text.endswith("TaskSteward 回传")
    # The main session keeps its own settings: no overrides on its turn.
    assert not any(a.startswith(("sandbox_mode", "model")) for a in fake.execs()[-1]["argv"])
    assert session_messages.delivered(h.home, text) == {"id": out["id"], "from": who.session_id}
    # A user typing the same marker without the recorded text is still the user.
    assert session_messages.delivered(h.home, text + " changed") is None


def test_the_main_session_sends_only_to_its_own_sessions(h: Harness, fake: FakeCodex) -> None:
    args = started(h)
    launched = sessions(h).launch(args)
    wait_done(h.home)
    who = Identity(role="orchestrator", session_id="orch-1", cwd=h.home.root)
    with pytest.raises(TswError):
        sessions(h).send(who, {"to": "thread-unknown", "message": "x"})
    out = sessions(h).send(who, {"to": launched["thread_id"], "message": "任务书已更新"})
    assert out["delivered"] == "accepted"
    wait_done(h.home, count=2)
    assert 'sandbox_mode="danger-full-access"' in fake.execs()[-1]["argv"]


@pytest.mark.use_case("UC-CODEX-003")
def test_a_delivered_message_is_not_recorded_as_the_users_words(
    h: Harness, fake: FakeCodex
) -> None:
    args = started(h)
    launched = sessions(h).launch(args)
    wait_done(h.home)
    thread = launched["thread_id"]
    who = Identity(role="orchestrator", session_id="orch-1", cwd=h.home.root)
    sent = sessions(h).send(who, {"to": thread, "message": "主会话：继续"})
    wait_done(h.home, count=2)
    text = fake.execs()[-1]["stdin"]
    cwd = str(h.home.root / "work" / "T001" / "a1")
    payload = {"session_id": thread, "cwd": cwd, "prompt": text, "hook_event_name": "x"}
    assert hook(h, "UserPromptSubmit", payload) is None
    out = hook(h, "UserPromptSubmit", {**payload, "prompt": "用户：我改主意了"})
    assert out is not None
    assert "已记录为 M-" in out["hookSpecificOutput"]["additionalContext"]
    recorded = [m["text"] for m in h.query("SELECT text FROM session_messages")]
    assert recorded == ["用户：我改主意了"]
    assert sent["id"].startswith("SM-")


def standby_then_dispatched(h: Harness) -> str:
    """T001 prestarted on a Codex thread, then dispatched to it: its title is due."""
    args = started(h, purpose="prestart")
    launched = sessions(h).launch(args)
    wait_done(h.home)
    h.run("task_dispatch", task_id="T001", user_turn=True)
    h.run("attempt_deliver", task_id="T001")
    return str(launched["thread_id"])


def test_session_apply_renames_the_title_tsw_gave(h: Harness, fake: FakeCodex) -> None:
    """§5.5: the title follows the ledger through the app-server, recorded like Claude's."""
    thread = standby_then_dispatched(h)
    out = sessions(h).apply({"task_id": "T001", "attempt": "a1", "action": "title"})
    assert out["done"] is True and not out["title"].startswith("[待命]")
    assert fake.threads()[thread]["name"] == out["title"]
    assert fake.requests("thread/read")[0] == {"threadId": thread}
    again = sessions(h).apply({"task_id": "T001", "attempt": "a1", "action": "title"})
    assert again["done"] is False and again["action"] == "none"


def test_session_apply_leaves_a_title_the_user_set(h: Harness, fake: FakeCodex) -> None:
    thread = standby_then_dispatched(h)
    state = json.loads(fake.state.read_text(encoding="utf-8"))
    state["threads"][thread]["name"] = "我的线程"
    fake.state.write_text(json.dumps(state), encoding="utf-8")
    kept = sessions(h).apply({"task_id": "T001", "attempt": "a1", "action": "title"})
    assert kept["done"] is False and kept["action"] == "none"
    assert kept["check"]["outcome"] == "user_title"
    assert fake.threads()[thread]["name"] == "我的线程"
    assert not fake.requests("thread/name/set")[1:]  # only the name given at launch


# ---------------------------------------------------------------- review r1 (T371)


def test_an_accepted_turn_whose_receipt_was_lost_is_not_delivered_again(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F1, fault injection: Codex accepted the first turn and tsw stopped before writing the
    receipt. The retry finds the delivery recorded before it started and binds; one turn ran."""
    from tsw.host import codex_sessions  # noqa: PLC0415

    args = started(h)
    real = codex_sessions.start_turn

    def accepted_then_lost(thread_id: str, prompt: str, **kw: Any) -> Any:
        real(thread_id, prompt, **kw)
        raise SystemExit("tsw stopped before the receipt was written")

    monkeypatch.setattr(codex_sessions, "start_turn", accepted_then_lost)
    with pytest.raises(SystemExit):
        sessions(h).launch(args)
    recovery = next((h.home.root / LAUNCH_DIR).glob("*.json"))
    record = json.loads(recovery.read_text(encoding="utf-8"))
    assert record["turn"]["accepted"] is False and record["turn"]["log"]
    monkeypatch.setattr(codex_sessions, "start_turn", real)
    out = sessions(h).launch(args)
    assert out["recorded"] == "attempt.bound"
    wait_done(h.home)
    assert len(fake.execs()) == 1 and not fake.queued()


def test_a_queued_turn_whose_outcome_was_lost_is_never_queued_again(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F1: the app held the thread, the queue command ran, tsw stopped before its receipt. The
    retry cannot see the queued message: unknown, nothing sent again, nothing recorded."""
    from tsw.host import codex_sessions  # noqa: PLC0415

    monkeypatch.setenv("FAKE_CODEX_EXEC", "writer")
    args = started(h)
    real = codex_sessions.start_turn

    def queued_then_lost(thread_id: str, prompt: str, **kw: Any) -> Any:
        real(thread_id, prompt, **kw)
        raise SystemExit("tsw stopped before the receipt was written")

    monkeypatch.setattr(codex_sessions, "start_turn", queued_then_lost)
    with pytest.raises(SystemExit):
        sessions(h).launch(args)
    monkeypatch.setattr(codex_sessions, "start_turn", real)
    out = sessions(h).launch(args)
    assert out["outcome"] == "unknown"
    assert len(fake.queued()) == 1 and len(fake.execs()) == 1
    assert attempt_row(h)["phase"] == "starting"
    assert list((h.home.root / LAUNCH_DIR).glob("*.json"))


def slow_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app holds the thread and the queue command answers after tsw's deadline."""
    from tsw.host import codex_threads  # noqa: PLC0415

    monkeypatch.setattr(codex_threads, "QUEUE_SECONDS", 1.0)
    monkeypatch.setenv("FAKE_CODEX_EXEC", "writer")
    monkeypatch.setenv("FAKE_CODEX_QUEUE", "hang")
    monkeypatch.setenv("FAKE_CODEX_QUEUE_SECONDS", "3")


def test_a_queue_command_that_times_out_is_unknown(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F4: the queue command did not answer in time: it may have queued the turn. The launch
    keeps its recovery file and records nothing, and a retry never queues again."""
    slow_queue(monkeypatch)
    args = started(h)
    out = sessions(h).launch(args)
    assert (out["outcome"], out["reason"]) == ("unknown", "queue_timeout")
    row = attempt_row(h)
    assert (row["phase"], row["generation_valid"]) == ("starting", 1)
    assert list((h.home.root / LAUNCH_DIR).glob("*.json"))
    again = sessions(h).launch(args)
    assert again["outcome"] == "unknown" and len(fake.queued()) == 1


def test_a_message_whose_queue_command_times_out_is_unknown(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = started(h)
    launched = sessions(h).launch(args)
    wait_done(h.home)
    slow_queue(monkeypatch)
    who = Identity(role="orchestrator", session_id="orch-1", cwd=h.home.root)
    out = sessions(h).send(who, {"to": launched["thread_id"], "message": "任务书已更新"})
    assert out["delivered"] == "unknown" and "不会重发" in out["note"]
    kept = h.home.root / "cache" / "session-messages" / f"{out['id']}.json"
    record = json.loads(kept.read_text(encoding="utf-8"))
    assert record["delivered"] == "unknown" and record["to"] == launched["thread_id"]


def lease_elsewhere(h: Harness, how: str) -> None:
    """The main session ``orch-1`` no longer holds a valid lease: ``other`` (another session
    holds it), ``expired`` (``orch-2``'s, run out) or ``released``."""
    h.ledger.commit(lease.release("orch-1", machine=MACHINE, actor=ORCH.actor()))
    if how in ("other", "expired"):
        other = Caller(role="orchestrator", session_id="orch-2", machine=MACHINE)
        minutes = 1 if how == "expired" else 1_000_000
        h.ledger.commit(
            lease.acquire("orch-2", machine=MACHINE, lease_minutes=minutes, actor=other.actor())
        )


REASONS = {"other": "lease_held", "expired": "lease_expired", "released": "lease_missing"}


@pytest.mark.parametrize("how", list(REASONS))
def test_without_the_lease_nothing_reaches_codex(h: Harness, fake: FakeCodex, how: str) -> None:
    """F2: session_launch, session_send and session_apply check the lease first."""
    args = started(h)
    lease_elsewhere(h, how)
    session = "orch-2" if how == "expired" else "orch-1"
    caller = Caller(role="orchestrator", session_id=session, machine=MACHINE)
    who = Identity(role="orchestrator", session_id=session, cwd=h.home.root)
    calls = (
        lambda: sessions(h, caller).launch(args),
        lambda: sessions(h, caller).send(who, {"to": "thread-1", "message": "x"}),
        lambda: sessions(h, caller).apply({"task_id": "T001", "attempt": "a1", "action": "title"}),
    )
    for call in calls:
        with pytest.raises(TswError) as raised:
            call()
        assert raised.value.details["reason"] == REASONS[how]
    assert fake.calls() == []
    assert not (h.home.root / LAUNCH_DIR).exists()


def test_a_failed_thread_read_records_nothing_and_can_be_retried(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F3: only Codex's own "not found" makes a thread missing; any other failure is a failed
    query: nothing recorded, the item stays due, the retry works."""
    thread = standby_then_dispatched(h)
    monkeypatch.setenv("FAKE_CODEX_FAIL", "thread/read")
    with pytest.raises(TswError) as raised:
        sessions(h).apply({"task_id": "T001", "attempt": "a1", "action": "title"})
    assert raised.value.details["reason"] == "thread_read_failed"
    row = h.query("SELECT * FROM session_titles WHERE task_id = 'T001'")[0]
    assert (row["missing"], row["asked"]) == (0, None)
    assert attempt_row(h)["phase"] == "live"
    monkeypatch.delenv("FAKE_CODEX_FAIL")
    out = sessions(h).apply({"task_id": "T001", "attempt": "a1", "action": "title"})
    assert out["done"] is True and fake.threads()[thread]["name"] == out["title"]


def test_a_thread_codex_does_not_know_is_missing(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F3: Codex's own not-found answer is what makes the thread missing."""
    thread = standby_then_dispatched(h)
    state = json.loads(fake.state.read_text(encoding="utf-8"))
    del state["threads"][thread]
    fake.state.write_text(json.dumps(state), encoding="utf-8")
    out = sessions(h).apply({"task_id": "T001", "attempt": "a1", "action": "title"})
    assert out["done"] is False and out["check"]["outcome"] == "missing"


# ---------------------------------------------------------------- review r3 (T371)

# A main session's MCP process that starts the first turn's runner and dies right after it,
# without any cleanup (os._exit): what a crash or a killed tool call leaves.
DYING_PARENT = """
import json, os, sys
from pathlib import Path
from tsw.config import load_config
from tsw.home import open_home
from tsw.host import codex_sessions, codex_threads
from tsw.ledger import Ledger
from tsw.machine.base import Caller

root, args, prompt_file = sys.argv[1:4]
big = Path(prompt_file).read_text(encoding="utf-8")
codex_sessions.worker_prompt = lambda *_, **__: big
codex_threads.wait_state = lambda *_, **__: os._exit(0)
home = open_home(Path(root))
caller = Caller(role="orchestrator", session_id="orch-1", machine="m1")
config = load_config(home).require_valid()
ledger = Ledger(home, machine="m1")
sessions = codex_sessions.CodexSessions(home, ledger, config, caller, dict(os.environ))
sessions.launch(json.loads(args))
os._exit(3)
"""


def test_a_parent_that_dies_after_starting_the_runner_leaves_a_whole_prompt(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """r3 F11: the prompt is a file written whole before any runner starts, never a pipe from
    the parent. A separate parent process starts the runner and exits at once; the retry in
    this process starts a runner for the same delivery; Codex runs once, with every byte."""
    monkeypatch.setenv("TSW_TEST_FAULTS", "codex_turn.slow_claim")
    monkeypatch.setenv("TSW_TEST_CLAIM_DELAY", "3")
    args = started(h)
    big = "tsw-session: big\n\n" + "测试提示语，大于一个管道缓冲区。\n" * 6000  # > 64 KiB
    assert len(big.encode("utf-8")) > 64 * 1024
    prompt_file = tmp_path / "big-prompt.txt"
    prompt_file.write_text(big, encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-c",
            DYING_PARENT,
            str(h.home.root),
            json.dumps(args),
            str(prompt_file),
        ],
        env=child_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr  # it died right after starting the runner
    record = json.loads(next((h.home.root / LAUNCH_DIR).glob("*.json")).read_text("utf-8"))
    out = sessions(h).launch(args)
    assert out["recorded"] == "attempt.bound"
    wait_done(h.home)
    turn = Path(h.home.root / record["turn"]["log"])
    assert len(lost_runners(turn.with_suffix(".lost"))) == 1  # the other runner ran nothing
    [run] = fake.execs()
    assert run["stdin_sha256"] == hashlib.sha256(big.encode("utf-8")).hexdigest()


def interrupted_after_spawn(h: Harness, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """T001's first turn: a slow runner started, then the parent interrupted."""
    from tsw.host import codex_threads  # noqa: PLC0415

    args = started(h)
    real = codex_threads.wait_state

    def interrupted(*_: Any, **__: Any) -> str:
        raise SystemExit("tsw stopped right after starting the runner")

    monkeypatch.setattr(codex_threads, "wait_state", interrupted)
    with pytest.raises(SystemExit):
        sessions(h).launch(args)
    monkeypatch.setattr(codex_threads, "wait_state", real)
    return args


def test_a_failed_replacement_runner_while_the_first_one_claims_is_unknown(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """r3 F10: the retry cannot start a runner, and the first runner holds the claim by then:
    unknown, the recovery file stays, Codex runs once (the first runner)."""
    from tsw.host import codex_threads  # noqa: PLC0415

    monkeypatch.setenv("TSW_TEST_FAULTS", "codex_turn.slow_claim")
    monkeypatch.setenv("TSW_TEST_CLAIM_DELAY", "2")
    monkeypatch.setenv("FAKE_CODEX_EXEC", "slow")
    args = interrupted_after_spawn(h, monkeypatch)

    def fails_once_claimed(*_: Any, **__: Any) -> Any:
        found = list((h.home.root / "cache" / "codex-turns").rglob("*.claim"))
        deadline = time.monotonic() + 30
        while not found and time.monotonic() < deadline:
            time.sleep(0.05)
            found = list((h.home.root / "cache" / "codex-turns").rglob("*.claim"))
        raise OSError("the replacement runner could not be started")

    monkeypatch.setattr(codex_threads, "_spawn", fails_once_claimed)
    out = sessions(h).launch(args)
    assert (out["outcome"], out["reason"]) == ("unknown", "unsettled")
    assert attempt_row(h)["phase"] == "starting"
    assert list((h.home.root / LAUNCH_DIR).glob("*.json"))
    wait_done(h.home)
    assert len(fake.execs()) == 1


def test_a_failed_replacement_runner_before_any_claim_gives_the_delivery_up(
    h: Harness, fake: FakeCodex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """r3 F10: the retry cannot start a runner and nobody claimed the delivery: tsw voids it,
    the generation is closed (not_created), and the late first runner runs nothing."""
    monkeypatch.setenv("TSW_TEST_FAULTS", "codex_turn.slow_claim")
    monkeypatch.setenv("TSW_TEST_CLAIM_DELAY", "5")
    args = interrupted_after_spawn(h, monkeypatch)
    monkeypatch.setenv("TSW_TEST_FAULTS", "codex_turn.slow_claim,codex_threads.spawn")
    out = sessions(h).launch(args)
    assert (out["outcome"], out["reason"]) == ("not_created", "unavailable")
    claim = next((h.home.root / "cache" / "codex-turns").rglob("*.claim"))
    assert claim.read_text(encoding="utf-8").strip() == "void"
    assert len(lost_runners(claim.with_suffix(".lost"))) == 1
    assert fake.execs() == []
