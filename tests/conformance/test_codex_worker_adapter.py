"""The ``codex-app-server`` interactive adapter against the session adapter expectations
(DN006 §4.1, §5.2, §7; CX006 §5, §10): idempotent creation, reconciliation of an unknown outcome
by the correlation tag, and the error codes. Codex is the stand-in ``fake_codex.py``, whose
app-server answers as codex-cli 0.163.0 did in the T369 and T371 measurements (simulated
evidence).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.codex_harness import FakeCodex, codex_harness, wait_done
from tests.machine_harness import ORCH, Harness
from tsw.errors import ErrorCode, TswError
from tsw.home import Home
from tsw.host.codex_sessions import CodexSessions
from tsw.plugins.catalog import SESSIONS

pytestmark = pytest.mark.use_case("UC-CODEX-004")


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeCodex:
    codex = FakeCodex(tmp_path / "fake-codex")
    for key, value in codex.env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PATH", codex.path(os.environ["PATH"]))
    return codex


def adapter(h: Harness) -> CodexSessions:
    return CodexSessions(h.home, h.ledger, h.config, ORCH, dict(os.environ), accept_seconds=30)


def start(h: Harness) -> dict[str, Any]:
    h.register("T001")
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    data = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)["events"][0][
        "data"
    ]
    return {"task_id": "T001", "attempt": data["attempt"], "generation": data["generation"]}


def test_the_declared_capabilities_admit_the_adapter_as_a_worker_host() -> None:
    caps = SESSIONS["codex-app-server"]
    # interactive needs a way to find a session by its generation alone (DN006 §4.1): the
    # correlation tag on the first message, written before the thread can run.
    assert caps.interactive and caps.execution == "direct" and not caps.dispatch_window


def test_creation_is_idempotent(home: Home, fake: FakeCodex) -> None:
    h = codex_harness(home)
    args = start(h)
    first = adapter(h).launch(args)
    second = adapter(h).launch(args)
    assert first["thread_id"] == second["thread_id"]
    assert len(fake.requests("thread/start")) == 1
    wait_done(home)
    assert len(fake.execs()) == 1


def test_an_unknown_outcome_is_reconciled_by_the_correlation_tag(
    home: Home, fake: FakeCodex
) -> None:
    """The thread ran but its recovery file is gone (§5.3 step 2): found by its folder and the
    tag on its first message, bound, and no second thread or turn."""
    h = codex_harness(home)
    args = start(h)
    name = h.query("SELECT session_name FROM attempts WHERE task_id = 'T001'")[-1]["session_name"]
    cwd = os.path.realpath(home.root / "work" / "T001" / "a1")
    thread = {"name": "t", "cwd": cwd, "preview": f"tsw-session: {name}\n", "archived": False}
    fake.state.write_text(
        json.dumps({"started": 1, "sections": [], "threads": {"thread-ran": thread}}),
        encoding="utf-8",
    )
    out = adapter(h).launch(args)
    assert (out["thread_id"], out["recorded"]) == ("thread-ran", "attempt.bound")
    assert not fake.requests("thread/start") and not fake.execs()


def test_the_error_codes(home: Home, fake: FakeCodex) -> None:
    h = codex_harness(home)
    args = start(h)
    with pytest.raises(TswError) as raised:
        adapter(h).launch({**args, "generation": args["generation"] + 1})
    assert raised.value.code is ErrorCode.REJECTED
    assert raised.value.details["reason"] == "invalid_attempt"
    with pytest.raises(TswError) as raised:
        adapter(h).launch({**args, "attempt": "a9"})
    assert raised.value.code is ErrorCode.REJECTED
    with pytest.raises(TswError) as raised:
        adapter(h).apply({"task_id": "T001", "attempt": "a1", "action": "rename"})
    assert raised.value.details["reason"] == "invalid_input"


def test_requests_have_the_measured_shapes(home: Home, fake: FakeCodex) -> None:
    h = codex_harness(home)
    out = adapter(h).launch(start(h))
    wait_done(home)
    start_params = fake.requests("thread/start")[0]
    assert set(start_params) == {"cwd", "sandbox", "approvalPolicy", "model"}
    assert fake.requests("threadSection/create")[0]["name"].startswith("TaskSteward · ")
    assert fake.execs()[0]["argv"][:5] == ["exec", "resume", out["thread_id"], "--json", "-c"]
