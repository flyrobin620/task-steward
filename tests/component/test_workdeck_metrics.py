"""Usage metrics for an embedding portal from a real data directory, ledger and projection
(UC-DIRECT-016, DN018 §2a, T427): the counts follow the ledger, reading writes nothing, an
unreadable projection answers 503 without local paths, and the manifest declares the page."""

from __future__ import annotations

import http.client
import sys
import threading
from datetime import datetime, timezone

import pytest

from tests.machine_harness import Harness
from tests.support import slack
from tsw.home import Home
from tsw.host import workdeck, workdeck_metrics
from tsw.host.status_app import StatusApp, make_server
from tsw.host.version import REPO_ROOT
from tsw.lease import TIME_FORMAT

mark = pytest.mark
UC = "UC-DIRECT-016"


@mark.use_case(UC)
def test_the_counts_follow_the_ledger_and_reading_writes_nothing(home: Home) -> None:
    h = Harness(home)
    for t in ("T001", "T002"):
        h.register(t)
        h.plan(t)
    app = StatusApp(home, token="tok")
    before = app.metrics()
    assert 'tsw_tasks{status="ready",kind="code"} 2' in before
    assert 'tsw_workers{phase="live"} 0' in before
    h.dispatch("T001", session="local_w1")
    tail = h.ledger.storage.tail()
    after = app.metrics()
    assert 'tsw_tasks{status="ready",kind="code"} 1' in after
    assert 'tsw_tasks{status="in_progress",kind="code"} 1' in after
    assert 'tsw_workers{phase="live"} 1' in after
    assert "tsw_repos_active 1" in after
    assert h.ledger.storage.tail() == tail


@mark.use_case(UC)
def test_a_worker_being_created_counts_as_starting(home: Home) -> None:
    h = Harness(home)
    h.register("T001")
    h.plan("T001")
    app = StatusApp(home, token="tok")
    h.run("task_dispatch", task_id="T001", workdir="~/wt/T001", user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    # requested, not reconciled yet: no session reference
    assert 'tsw_workers{phase="starting"} 1' in app.metrics()
    data = started["events"][0]["data"]
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt=data["attempt"],
        generation=data["generation"],
        outcome="created",
        session_ref="local_w1",
        brief_delivered=True,
        receipt={"model": "claude-opus-5-5[1m]"},
    )
    after = app.metrics()
    assert 'tsw_workers{phase="starting"} 0' in after
    assert 'tsw_workers{phase="live"} 1' in after


@mark.use_case(UC)
def test_a_finished_tasks_worker_is_not_counted(home: Home) -> None:
    # the attempt of an accepted task keeps phase live until its session is archived
    h = Harness(home)
    app = StatusApp(home, token="tok")
    h.complete("T001")
    assert h.status("T001") in workdeck_metrics.FINISHED
    assert h.query("SELECT phase FROM attempts WHERE task_id = 'T001'")[0]["phase"] == "live"
    assert 'tsw_workers{phase="live"} 0' in app.metrics()


@mark.use_case(UC)
def test_an_unreadable_projection_answers_503_over_http(home: Home) -> None:
    Harness(home)
    app = StatusApp(home, token="tok")
    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        home.path("cache/state.sqlite").write_bytes(b"not a database" * 100)
        conn = http.client.HTTPConnection("127.0.0.1", app.port, timeout=slack(30))
        conn.request(
            "GET",
            workdeck_metrics.METRICS_PATH,
            headers={"Host": f"127.0.0.1:{app.port}", "Cookie": f"tsw_status_{app.port}=tok"},
        )
        response = conn.getresponse()
        body = response.read().decode("utf-8")
        conn.close()
        assert response.status == 503
        assert str(home.root) not in body
    finally:
        server.shutdown()
        server.server_close()


@mark.use_case(UC)
def test_the_manifest_declares_the_metrics_page(home: Home) -> None:
    value = workdeck.manifest(home.root, python=sys.executable, checkout=REPO_ROOT)
    assert value["metrics"] == workdeck_metrics.declaration()


def at_harness_clock(h: Harness) -> str:
    """The page with ages and the lease measured at the harness's clock, not the wall clock."""
    now = datetime.strptime(h.clock.now, TIME_FORMAT).replace(tzinfo=timezone.utc)
    with h.ledger.view() as conn:
        return workdeck_metrics.page(conn, now=now)


@mark.use_case(UC)
def test_completions_review_rounds_attempts_and_the_lease_follow_the_ledger(home: Home) -> None:
    h = Harness(home)
    app = StatusApp(home, token="tok")
    before = app.metrics()
    assert 'tsw_tasks_completed_total{kind="code",outcome="accepted"} 0' in before
    assert 'tsw_review_rounds_total{verdict="pass",reviewer="codex-app-server"} 0' in before
    # the harness's orchestrator holds the lease
    assert 'tsw_scheduler_lease{state="held"} 1' in at_harness_clock(h)
    h.complete("T001")  # one passing round by codex-app-server, then submitted
    done = app.metrics()
    assert 'tsw_tasks_completed_total{kind="code",outcome="accepted"} 0' in done
    h.run("user_accept", task_id="T001", user_source=h.source("T001", 1, "accept"))
    h.register("T002")
    h.plan("T002")
    h.run("task_cancel", task_id="T002", user_source=h.source("T002", 1, "cancel", "不做了"))
    tail = h.ledger.storage.tail()
    after = app.metrics()
    assert 'tsw_tasks_completed_total{kind="code",outcome="accepted"} 1' in after
    assert 'tsw_tasks_completed_total{kind="code",outcome="cancelled"} 1' in after
    assert 'tsw_review_rounds_total{verdict="pass",reviewer="codex-app-server"} 1' in after
    assert 'tsw_attempts{purpose="dispatch",phase="live"} 1' in after
    # the model the reviewer ran is not on the page, only its adapter
    assert "gpt-6-astra" not in after and "任务" not in after
    page = at_harness_clock(h)
    assert 'tsw_scheduler_lease{state="held"} 1' in page
    assert 'tsw_scheduler_lease{state="none"} 0' in page
    assert h.ledger.storage.tail() == tail


@mark.use_case(UC)
def test_findings_and_a_used_up_review_budget_are_counted(home: Home) -> None:
    h = Harness(home, {"review": {"max_rounds": 1}})
    h.register("T001")
    h.plan("T001")
    w = h.dispatch("T001")
    app = StatusApp(home, token="tok")
    r1 = h.review_round(
        w,
        "T001",
        "h1",
        findings=[
            {
                "id": "F1",
                "severity": "high",
                "category": "correctness",
                "location": {"path": "a.py", "line": 1},
                "claim": "c",
                "evidence": "e",
                "suggestion": "s",
            }
        ],
    )
    reviewed = app.metrics()
    assert (
        'tsw_review_rounds_total{verdict="changes_requested",reviewer="codex-app-server"} 1'
        in reviewed
    )
    assert 'tsw_review_findings{severity="high",disposition="untriaged"} 1' in reviewed
    h.run(
        "review_triage",
        w,
        task_id="T001",
        round=r1,
        items=[{"finding": "F1", "action": "fix", "reason": "确认"}],
    )
    h.run(
        "review_decide",
        w,
        task_id="T001",
        round=r1,
        decision="escalate",
        head="h1",
        escalate_kind="budget_exhausted",
        suggestion="再给一轮",
    )
    after = app.metrics()
    assert 'tsw_review_findings{severity="high",disposition="untriaged"} 0' in after
    assert 'tsw_review_findings{severity="high",disposition="fix"} 1' in after
    assert "tsw_review_budget_exhausted_total 1" in after
