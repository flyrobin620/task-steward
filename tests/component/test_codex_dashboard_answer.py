"""The Dashboard's answer to a Codex worker's question (DN006 §8.10, CX006 §13; T371 review r9).

On a Codex data directory the user's words become one turn of the worker's thread, run in its
session folder with the worker's settings (``codex exec resume``; ``codex queue`` while the app
holds the thread), exactly as the Dashboard tags them and without tsw's session-message marker.
An uncertain outcome is ``unknown`` and never written again. ``codex`` is the stand-in
``tests/fixtures/fake_codex.py`` (simulated evidence); the Claude path is covered unchanged by
tests/component/test_dashboard_answer.py.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from tests.codex_harness import FakeCodex, codex_harness, wait_done
from tests.machine_harness import MACHINE, Harness
from tsw import lease
from tsw.home import Home
from tsw.host.status_app import StatusApp
from tsw.machine.ask_user import dashboard_tagged
from tsw.machine.base import Caller

pytestmark = pytest.mark.use_case("UC-DIRECT-013")
THREAD = "019a-worker-thread"


@pytest.fixture(autouse=True)
def same_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)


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


def asked(h: Harness) -> tuple[Caller, str]:
    h.register("T001")
    h.plan("T001")
    worker = h.dispatch("T001", session=THREAD)
    out = h.run("ask_user", worker, task_id="T001", question="用方案 A 还是 B？")
    return worker, str(out["events"][0]["data"]["request_id"])


@pytest.fixture
def app(h: Harness) -> StatusApp:
    """One Dashboard run: it remembers what it sent."""
    return StatusApp(h.home, token="t" * 32)


def answer(app: StatusApp, request_id: str, text: str, command: str) -> tuple[int, dict[str, Any]]:
    status, result = app.answer(
        "T001", {"request_id": request_id, "text": text, "command_id": command}
    )
    return int(status), result


def test_the_answer_is_a_turn_of_the_worker_thread_with_the_users_words(
    h: Harness, fake: FakeCodex, app: StatusApp
) -> None:
    _, request_id = asked(h)
    status, result = answer(app, request_id, "方案 A", "dashboard-answer-codex-1")
    assert status == 200 and result["state"] == "sent"
    wait_done(h.home)
    [run] = fake.execs()
    assert run["argv"][:3] == ["exec", "resume", THREAD]
    # The worker's own settings, as session_launch runs its turns.
    assert 'model="gpt-6-astra"' in run["argv"]
    assert 'sandbox_mode="danger-full-access"' in run["argv"]
    assert 'approval_policy="never"' in run["argv"]
    # The session folder: the attempt's execution directory.
    workdir = h.query("SELECT workdir FROM attempts WHERE task_id = 'T001'")[0]["workdir"]
    assert Path(run["cwd"]).resolve() == Path(workdir).expanduser().resolve()
    # Exactly the Dashboard's tagged words; not another session's message.
    assert run["stdin"] == dashboard_tagged(request_id, "方案 A")
    assert "<tsw-session-message" not in run["stdin"]


def test_a_thread_the_app_holds_gets_the_answer_through_the_queue(
    h: Harness, fake: FakeCodex, app: StatusApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_EXEC", "writer")
    _, request_id = asked(h)
    status, result = answer(app, request_id, "方案 B", "dashboard-answer-codex-2")
    assert status == 200 and result["state"] == "sent"
    [queued] = fake.queued()
    assert queued["argv"][:4] == ["queue", "--thread", THREAD, "--message"]
    assert queued["argv"][4] == dashboard_tagged(request_id, "方案 B")


def test_an_answer_whose_queue_command_times_out_is_unknown_and_not_sent_again(
    h: Harness, fake: FakeCodex, app: StatusApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tsw.host import codex_threads  # noqa: PLC0415

    monkeypatch.setattr(codex_threads, "QUEUE_SECONDS", 1.0)
    monkeypatch.setenv("FAKE_CODEX_EXEC", "writer")
    monkeypatch.setenv("FAKE_CODEX_QUEUE", "hang")
    monkeypatch.setenv("FAKE_CODEX_QUEUE_SECONDS", "3")
    _, request_id = asked(h)
    status, result = answer(app, request_id, "方案 A", "dashboard-answer-codex-3")
    assert status == 502 and result["code"] == "unknown"
    assert "不会自动重发" in result["message"]
    # The stand-in logs the queue call only once it has started, which a loaded machine may
    # not do before the deadline ends it: count what was sent, then that nothing more is.
    sent = len(fake.queued())
    status, again = answer(app, request_id, "方案 A", "dashboard-answer-codex-3")
    assert again["duplicate"] is True and len(fake.queued()) == sent <= 1


@pytest.mark.use_case("UC-CODEX-004")
def test_the_first_prompt_of_a_codex_worker_is_not_recorded_as_the_users(h: Harness) -> None:
    """PR review thread 3: the hook sees the exact prompt session_launch gave the thread."""
    from tsw.host.guard import Guard, host_env  # noqa: PLC0415
    from tsw.ledger import Ledger  # noqa: PLC0415
    from tsw.roles import rendered_worker, worker_prompt  # noqa: PLC0415

    h.register("T001")
    h.plan("T001")
    h.dispatch("T001", session=THREAD)
    instructions = rendered_worker("codex").decode("utf-8")
    prompt = worker_prompt(instructions, "T001", "a1", "dispatch", tag="T001-a1-worker")

    def submit(text: str) -> None:
        payload = {"session_id": THREAD, "cwd": str(h.home.root), "prompt": text}
        g = Guard(h.home, host_env(dict(os.environ), payload, "codex"), payload)
        g.machine = MACHINE
        g.ledger = Ledger(h.home, clock=h.clock, machine=MACHINE)
        g.run("UserPromptSubmit")

    submit(prompt)
    assert h.query("SELECT * FROM session_messages") == []
    submit("请改用方案 B")
    [row] = h.query("SELECT text FROM session_messages")
    assert row["text"] == "请改用方案 B"
