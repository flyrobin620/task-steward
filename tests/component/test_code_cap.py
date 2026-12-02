"""Each repository's cap on concurrently running code tasks (DN002 §5.11, G-CAP, T392)."""

from __future__ import annotations

from typing import Any

import pytest

from tests.machine_harness import Harness
from tsw.errors import TswError
from tsw.home import Home
from tsw.host import inbox as inbox_mod
from tsw.machine.base import Caller

mark = pytest.mark
PAUSE = {"category": "external", "owner": "o", "next_action": "n", "resume_condition": "r"}


def repos(**caps: int | None) -> dict[str, Any]:
    """Repositories ``demo`` and ``other``; a cap given for one is configured, others are not."""
    out: dict[str, Any] = {}
    for name in ("demo", "other"):
        entry: dict[str, Any] = {"path": f"~/src/{name}"}
        if caps.get(name) is not None:
            entry["scheduling"] = {"max_code_tasks": caps[name]}
        out[name] = entry
    return {"repositories": out}


def refused(h: Harness, task_id: str, **inp: Any) -> dict[str, Any]:
    """Dispatch refused by G-CAP: the error's details. The task stays ready and nothing is
    recorded for it (its version is unchanged)."""
    before = h.task(task_id)
    phases = h.query("SELECT attempt, phase FROM attempts WHERE task_id = ?", task_id)
    args = inp or {"workdir": f"~/wt/{task_id}", "user_turn": True}
    with pytest.raises(TswError) as exc:
        h.run("task_dispatch", task_id=task_id, **args)
    assert exc.value.details["reason"] == "code_cap"
    after = h.task(task_id)
    assert (after["status"], after["version"]) == ("ready", before["version"])
    assert h.query("SELECT attempt, phase FROM attempts WHERE task_id = ?", task_id) == phases
    return dict(exc.value.details)


def capped(h: Harness) -> list[dict[str, Any]]:
    with h.ledger.view() as conn:
        return inbox_mod.attention(conn, h.ledger.storage, h.config)["code_cap"]


def ready(h: Harness, *task_ids: str, **overrides: Any) -> None:
    for task_id in task_ids:
        h.register(task_id, **overrides)
        h.plan(task_id)


@mark.use_case("UC-DISPATCH-003")
@mark.transition("G-CAP")
@mark.transition("T07")
def test_unconfigured_repository_takes_two_code_tasks(home: Home) -> None:
    h = Harness(home, repos())
    ready(h, "T001", "T002", "T003")
    workers = {t: h.dispatch(t) for t in ("T001", "T002")}
    details = refused(h, "T003")
    assert details["repositories"] == [
        {
            "repo": "demo",
            "max_code_tasks": 2,
            "source": "default",
            "used": 2,
            "holders": ["T001", "T002"],
        }
    ]
    # attention lists the waiting task with the repository that is full.
    assert capped(h) == [{"task_id": "T003", "repositories": details["repositories"]}]
    # A submitted task (verifying) no longer holds a place: T003 may go.
    h.finalize(workers["T001"], "T001")
    h.submit(workers["T001"], "T001")
    assert h.status("T001") == "verifying"
    assert capped(h) == []
    h.dispatch("T003")
    assert h.status("T003") == "in_progress"


@mark.use_case("UC-DISPATCH-003")
@mark.transition("G-CAP")
def test_a_paused_task_frees_its_place_and_resumes_to_ready_when_full(home: Home) -> None:
    h = Harness(home, repos())
    ready(h, "T001", "T002", "T003")
    first = h.dispatch("T001")
    h.dispatch("T002")
    refused(h, "T003")
    h.run("task_pause", first, task_id="T001", worker_stopped=True, **PAUSE)
    assert h.status("T001") == "paused"
    h.dispatch("T003")
    # Resuming T001 now finds demo full: T21 back to ready, not T20 (DN002 §5.3).
    out = h.run("task_resume", task_id="T001", condition_met=True, note="条件满足")
    assert out["events"][0]["data"]["transition"] == "T21"
    assert h.status("T001") == "ready"
    assert [c["task_id"] for c in capped(h)] == ["T001"]


@mark.use_case("UC-DISPATCH-003")
@mark.transition("G-CAP")
@pytest.mark.parametrize("cap", [1, 3])
def test_the_configured_cap_applies(home: Home, cap: int) -> None:
    h = Harness(home, repos(demo=cap))
    ids = [f"T00{n}" for n in range(1, cap + 2)]
    ready(h, *ids)
    for task_id in ids[:cap]:
        h.dispatch(task_id)
    details = refused(h, ids[cap])
    (full,) = details["repositories"]
    assert (full["max_code_tasks"], full["source"], full["used"]) == (
        cap,
        "repositories.demo.scheduling.max_code_tasks",
        cap,
    )
    # Another repository has its own places.
    h.register("T009", repo="other")
    h.plan("T009")
    h.dispatch("T009")


@mark.use_case("UC-DISPATCH-003")
@mark.transition("G-CAP")
def test_research_and_design_tasks_are_not_capped(home: Home) -> None:
    h = Harness(home, repos(demo=1))
    ready(h, "T001")
    h.dispatch("T001")
    ready(h, "T002", kind="research")
    ready(h, "T003", kind="design")
    h.dispatch("T002")
    h.dispatch("T003")
    assert h.status("T002") == h.status("T003") == "in_progress"
    # Neither holds a place either: with T001 gone, a code task goes.
    h.run(
        "task_pause",
        Caller("worker", "w-T001-1", "m1"),
        task_id="T001",
        worker_stopped=True,
        **PAUSE,
    )
    ready(h, "T004")
    h.dispatch("T004")


@mark.use_case("UC-DISPATCH-003")
@mark.transition("G-CAP")
def test_extra_repositories_take_a_place_too(home: Home) -> None:
    h = Harness(home, repos(other=1))
    ready(h, "T001", extra_repos=["other"])
    h.dispatch("T001")
    # T002's primary repository is other, full with T001's extra place.
    ready(h, "T002", repo="other")
    details = refused(h, "T002")
    assert details["repositories"][0]["repo"] == "other"
    assert details["repositories"][0]["holders"] == ["T001"]
    # demo has room: a task of demo alone goes.
    ready(h, "T003")
    h.dispatch("T003")


@mark.use_case("UC-DISPATCH-003")
@mark.transition("G-CAP")
def test_prestart_is_not_capped_and_a_standby_session_takes_no_place(home: Home) -> None:
    h = Harness(home, repos(demo=1))
    ready(h, "T001", "T002")
    h.dispatch("T001")
    # demo is full, yet T002 may get a standby session (DN002 §5.11).
    started = h.run("attempt_start", task_id="T002", purpose="prestart", user_turn=True)
    data = started["events"][0]["data"]
    h.run(
        "attempt_reconcile",
        task_id="T002",
        attempt=data["attempt"],
        generation=data["generation"],
        outcome="created",
        session_ref="w-standby",
    )
    # Delivering to it is a dispatch: refused while demo is full; the standby session stays.
    details = refused(h, "T002", user_turn=False)
    assert details["repositories"][0]["holders"] == ["T001"]
    assert h.query("SELECT phase FROM attempts WHERE task_id = 'T002'") == [{"phase": "standby"}]
    assert [c["task_id"] for c in capped(h)] == ["T002"]
    # With T001 paused the place is free: the standby session gets the task.
    h.run(
        "task_pause",
        Caller("worker", "w-T001-1", "m1"),
        task_id="T001",
        worker_stopped=True,
        **PAUSE,
    )
    h.run("task_dispatch", task_id="T002", user_turn=False)
    assert h.status("T002") == "dispatching"
