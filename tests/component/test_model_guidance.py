"""Component tests for tasks.worker, model freezing, spares, and model_guidance (DN051)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.machine_harness import Harness
from tsw import guidance
from tsw.commands import Command
from tsw.config import CONFIG_FILE, load_config
from tsw.errors import TswError
from tsw.events import EventDraft
from tsw.home import Home
from tsw.review import run as review_run


def _write_config(home: Home, data: dict[str, Any]) -> None:
    home.path(CONFIG_FILE).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


@pytest.mark.use_case("UC-GUIDE-001")
@pytest.mark.transition("T01")
@pytest.mark.transition("T07")
def test_global_gpt_task_neon_author_gpt_end_to_end(home: Home) -> None:
    """Global gpt-6.3-astra, task overrides worker=gemini-4-neon & author=gpt-6.3-astra."""
    h = Harness(
        home,
        {
            "roles": {"worker": {"model": "gpt-6.3-astra", "effort": "high"}},
            "model_guidance": guidance.default_gpt_preset(),
        },
    )
    h.register(
        "T001",
        kind="code",
        worker={"model": "gemini-4-neon", "effort": "high", "author_model": "gpt-6.3-astra"},
    )
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    assert started["worker"] == {"model": "gemini-4-neon", "effort": "high"}
    event_data = started["events"][0]["data"]
    assert event_data["worker_model"] == "gemini-4-neon"
    assert event_data["worker_effort"] == "high"

    h.ledger.rebuild()
    with h.ledger.view() as conn:
        attempt = conn.execute(
            "SELECT worker_model, worker_effort FROM attempts "
            "WHERE task_id = 'T001' AND attempt = 'a1'"
        ).fetchone()
    assert attempt["worker_model"] == "gemini-4-neon"
    assert attempt["worker_effort"] == "high"

    brief = home.path("runs/T001/a1/brief.md").read_text(encoding="utf-8")
    assert "安全与信任边界约束" in brief
    assert "过度防御与信任边界反审清单" in brief


@pytest.mark.use_case("UC-GUIDE-001")
@pytest.mark.transition("T07")
def test_frozen_attempt_model_survives_global_config_switch(home: Home, tmp_path: Path) -> None:
    """Starting under global GPT then switching global to Neon still injects Rule B on review."""
    h = Harness(
        home,
        {
            "roles": {
                "worker": {"model": "gpt-6.3-astra", "effort": "high"},
                "reviewer": {"session": "copilot-cli", "model": "gemini-4-neon", "effort": "high"},
            },
            "model_guidance": guidance.default_gpt_preset(),
        },
    )
    h.register("T001", kind="code")
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    gen = started["events"][0]["data"]["generation"]
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=gen,
        outcome="created",
        session_ref="w-1",
        brief_delivered=True,
    )

    # Switch global worker model to Neon after the attempt is already running on GPT.
    current_cfg = json.loads(home.path(CONFIG_FILE).read_text(encoding="utf-8"))
    current_cfg["roles"]["worker"]["model"] = "gemini-4-neon"
    _write_config(home, current_cfg)
    reloaded = load_config(home).require_valid()

    with h.ledger.view() as conn:
        row = dict(conn.execute("SELECT * FROM tasks WHERE task_id = 'T001'").fetchone())
        attempt = dict(
            conn.execute(
                "SELECT * FROM attempts WHERE task_id = 'T001' AND attempt = 'a1'"
            ).fetchone()
        )
    assert attempt["worker_model"] == "gpt-6.3-astra"
    prompt = review_run.render_request(
        home,
        reloaded,
        row,
        workdir=tmp_path,
        is_git=False,
        round_no=1,
        head="h1",
        base=None,
        notes=None,
        previous=None,
        model="gemini-4-neon",
        effort="high",
        attempt=attempt,
    )
    assert "过度防御与信任边界反审清单" in prompt


@pytest.mark.use_case("UC-GUIDE-001")
@pytest.mark.transition("E07")
def test_task_update_worker_preserve_replace_clear_and_rerender_brief(home: Home) -> None:
    h = Harness(
        home,
        {
            "roles": {"worker": {"model": "gemini-4-neon", "effort": "high"}},
            "model_guidance": guidance.default_gpt_preset(),
        },
    )
    h.register("T001", kind="design", worker={"author_model": "gpt-6.3-astra"})
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt="a1",
        generation=started["events"][0]["data"]["generation"],
        outcome="created",
        session_ref="w-1",
        brief_delivered=True,
    )
    brief_path = home.path("runs/T001/a1/brief.md")
    assert "安全与信任边界约束" in brief_path.read_text(encoding="utf-8")

    # Omitting worker preserves existing override.
    h.run(
        "task_update",
        task_id="T001",
        goal="updated goal r2",
        acceptance=["a1"],
        user_source=h.source("T001", 1, "change", "更新目标"),
    )
    assert guidance.worker_overrides(h.task("T001")) == {"author_model": "gpt-6.3-astra"}
    assert "安全与信任边界约束" in brief_path.read_text(encoding="utf-8")

    # Passing worker={} clears override and re-renders brief without GPT guidance.
    h.run(
        "task_update",
        task_id="T001",
        goal="updated goal r3",
        acceptance=["a1"],
        worker={},
        user_source=h.source("T001", 2, "change", "清除 worker 覆盖"),
    )
    assert guidance.worker_overrides(h.task("T001")) == {}
    text = brief_path.read_text(encoding="utf-8")
    assert "updated goal r3" in text
    assert "安全与信任边界约束" not in text

    # Rebuild preserves cleared worker override.
    h.ledger.rebuild()
    assert guidance.worker_overrides(h.task("T001")) == {}


@pytest.mark.use_case("UC-GUIDE-001")
@pytest.mark.transition("T07")
def test_spare_claim_freezes_spare_model_and_rejects_mismatch(home: Home) -> None:
    h = Harness(
        home,
        {
            "roles": {"worker": {"model": "gpt-6.3-astra", "effort": "high"}},
            "scheduling": {"spare": {"enabled": True, "count": 2, "max_age_hours": 24}},
            "model_guidance": guidance.default_gpt_preset(),
        },
    )
    spare = h.run("spare_start", user_turn=True)
    sid = spare["spare_id"]
    h.run("spare_reconcile", spare_id=sid, outcome="created", session_ref="sp-1")

    # Task explicitly asking for gemini-4-neon must NOT claim a gpt-6.3-astra spare.
    h.register("T001", kind="code", worker={"model": "gemini-4-neon"})
    h.plan("T001")
    with pytest.raises(TswError) as no_match:
        h.run("task_dispatch", task_id="T001", user_turn=False, spare=True)
    assert no_match.value.details["reason"] == "no_spare"
    assert no_match.value.details["wanted_model"] == "gemini-4-neon"

    # Switch global worker model to Neon; task without explicit model override claims S1 and
    # freezes S1's actual launch model (gpt-6.3-astra) onto attempts.worker_model + brief.md.
    current_cfg = json.loads(home.path(CONFIG_FILE).read_text(encoding="utf-8"))
    current_cfg["roles"]["worker"]["model"] = "gemini-4-neon"
    _write_config(home, current_cfg)
    h.config = load_config(home).require_valid()

    h.register("T002", kind="code")
    h.plan("T002")
    h.run("task_dispatch", task_id="T002", user_turn=False, spare=True)
    claimed = h.run(
        "attempt_start", task_id="T002", purpose="dispatch", user_turn=False, spare="auto"
    )
    assert claimed["worker"] == {"model": "gpt-6.3-astra", "effort": "high"}
    with h.ledger.view() as conn:
        attempt = conn.execute(
            "SELECT worker_model FROM attempts WHERE task_id = 'T002' AND attempt = 'a1'"
        ).fetchone()
    assert attempt["worker_model"] == "gpt-6.3-astra"
    assert "安全与信任边界约束" in home.path("runs/T002/a1/brief.md").read_text(encoding="utf-8")


@pytest.mark.use_case("UC-GUIDE-001")
def test_old_events_without_worker_fields_rebuild_cleanly(home: Home) -> None:
    """Historical events lacking worker / worker_model fields rebuild cleanly."""
    h = Harness(home, {"version": 1})
    h.ledger.commit(
        Command(
            actor={"role": "orchestrator", "session_id": "orch-1", "machine": "m1"},
            input={"op": "legacy_register"},
            build=lambda _ctx: [
                EventDraft(
                    type="task.registered",
                    task_id="T099",
                    revision=1,
                    data={
                        "title": "legacy task",
                        "repo": "r",
                        "kind": "code",
                        "goal": "g",
                        "acceptance": ["a"],
                        "spec_path": "todo/T099.md",
                        "spec_sha256": "0" * 64,
                    },
                ),
                EventDraft(
                    type="spare.start_requested",
                    data={
                        "spare_id": "S1",
                        "number": 1,
                        "session_name": "spare-s1",
                        "workdir": "work/_spares/S1",
                        "title": "[备用] S1",
                        "prompt": "p",
                        "adapter": "claude-app",
                        "controller": "orch-1",
                        "model": "gpt-6.3-astra",
                        "effort": "high",
                    },
                ),
            ],
        )
    )
    h.ledger.rebuild()
    assert h.task("T099")["worker"] == "{}"
    with h.ledger.view() as conn:
        sp = conn.execute("SELECT model, effort FROM spares WHERE spare_id = 'S1'").fetchone()
    assert sp["model"] == "gpt-6.3-astra"
    assert sp["effort"] == "high"
