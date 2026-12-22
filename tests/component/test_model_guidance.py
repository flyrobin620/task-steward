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
def test_no_worktree_dispatch_syncs_brief_when_global_model_changes_before_start(
    home: Home,
) -> None:
    """Switching global model between dispatch and start syncs brief without worktree."""
    h = Harness(
        home,
        {
            "roles": {"worker": {"model": "gemini-4-neon", "effort": "high"}},
            "model_guidance": guidance.default_gpt_preset(),
        },
    )
    # repo="demo" has no local checkout on disk, so made/create are both None.
    h.register("T001", repo="demo", kind="design")
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    brief_path = home.path("runs/T001/a1/brief.md")
    assert "安全与信任边界约束" not in brief_path.read_text(encoding="utf-8")

    # Switch global worker model Neon -> GPT before attempt_start.
    cfg = json.loads(home.path(CONFIG_FILE).read_text(encoding="utf-8"))
    cfg["roles"]["worker"]["model"] = "gpt-6.3-astra"
    _write_config(home, cfg)
    h.config = load_config(home).require_valid()

    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    assert started["worker"]["model"] == "gpt-6.3-astra"
    assert "安全与信任边界约束" in brief_path.read_text(encoding="utf-8")

    # Reverse direction: dispatch under GPT, switch to Neon before attempt_start -> Rule A removed.
    h.register("T002", repo="demo", kind="design")
    h.plan("T002")
    h.run("task_dispatch", task_id="T002", user_turn=True)
    brief2 = home.path("runs/T002/a1/brief.md")
    assert "安全与信任边界约束" in brief2.read_text(encoding="utf-8")

    cfg["roles"]["worker"]["model"] = "gemini-4-neon"
    _write_config(home, cfg)
    h.config = load_config(home).require_valid()

    started2 = h.run("attempt_start", task_id="T002", purpose="dispatch", user_turn=True)
    assert started2["worker"]["model"] == "gemini-4-neon"
    assert "安全与信任边界约束" not in brief2.read_text(encoding="utf-8")


@pytest.mark.use_case("UC-GUIDE-001")
@pytest.mark.transition("T09")
def test_mixed_spare_pool_wrong_id_abandons_dispatch_and_releases_resources(home: Home) -> None:
    """Explicitly claiming a wrong-model spare abandons dispatch (T09) and releases resources."""
    h = Harness(
        home,
        {
            "roles": {"worker": {"model": "gpt-6.3-astra", "effort": "high"}},
            "scheduling": {"spare": {"enabled": True, "count": 4, "max_age_hours": 24}},
            "model_guidance": guidance.default_gpt_preset(),
        },
    )
    sp_gpt = h.run("spare_start", user_turn=True)["spare_id"]
    h.run("spare_reconcile", spare_id=sp_gpt, outcome="created", session_ref="sp-gpt")

    cfg = json.loads(home.path(CONFIG_FILE).read_text(encoding="utf-8"))
    cfg["roles"]["worker"]["model"] = "gemini-4-neon"
    _write_config(home, cfg)
    h.config = load_config(home).require_valid()
    sp_neon = h.run("spare_start", user_turn=True)["spare_id"]
    h.run("spare_reconcile", spare_id=sp_neon, outcome="created", session_ref="sp-neon")

    h.register("T001", kind="code", worker={"model": "gemini-4-neon"})
    h.plan("T001", resources=["res-lock"])
    h.run("task_dispatch", task_id="T001", user_turn=False, spare=True)

    # Naming the GPT spare explicitly must trigger T09 abandon, freeing resources & returning ready.
    res = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=False, spare=sp_gpt)
    assert res["abandoned"] is True
    assert res["reason"] == "spare_model_mismatch"
    assert res["wanted_model"] == "gemini-4-neon"
    assert h.status("T001") == "ready"
    with h.ledger.view() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM resource_claims WHERE status != 'released'"
            ).fetchone()[0]
            == 0
        )
        sp_status = conn.execute(
            "SELECT status FROM spares WHERE spare_id = ?", (sp_gpt,)
        ).fetchone()["status"]
    assert sp_status == "available"

    # Can dispatch again and claim the matching Neon spare.
    h.run("task_dispatch", task_id="T001", user_turn=False, spare=True)
    ok = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=False, spare=sp_neon)
    assert ok.get("abandoned") is None
    assert ok["worker"]["model"] == "gemini-4-neon"


@pytest.mark.use_case("UC-GUIDE-001")
def test_config_change_enables_model_guidance_without_permission_source(home: Home) -> None:
    """Enabling model_guidance via config_change succeeds without user_source (non-permission)."""
    h = Harness(home, {"version": 1})
    res = h.run(
        "config_change",
        ops=[{"op": "set", "path": "model_guidance", "value": guidance.default_gpt_preset()}],
        reason="enable built-in gpt model guidance",
    )
    assert res["events"][0]["type"] == "config.changed"
    reloaded = load_config(home).require_valid()
    assert reloaded.get("model_guidance.enabled") is True
    assert "gpt" in reloaded.get("model_guidance.series")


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
    """Historical events (legacy Claude & Copilot attempt starts) rebuild and downgrade cleanly."""
    import sqlite3  # noqa: PLC0415

    from tsw.projection import REDUCER_VERSION  # noqa: PLC0415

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
                        "title": "legacy claude task",
                        "repo": "r",
                        "kind": "code",
                        "goal": "g",
                        "acceptance": ["a"],
                        "spec_path": "todo/T099.md",
                        "spec_sha256": "0" * 64,
                    },
                ),
                EventDraft(
                    type="attempt.start_requested",
                    task_id="T099",
                    revision=1,
                    attempt="a1",
                    data={
                        "attempt": "a1",
                        "generation": 1,
                        "session_name": "t099-a1-g1",
                        "purpose": "dispatch",
                        "controller": "orch-1",
                        "adapter": "claude-app",
                    },
                ),
                EventDraft(
                    type="task.registered",
                    task_id="T100",
                    revision=1,
                    data={
                        "title": "legacy copilot task",
                        "repo": "r",
                        "kind": "code",
                        "goal": "g",
                        "acceptance": ["a"],
                        "spec_path": "todo/T100.md",
                        "spec_sha256": "1" * 64,
                    },
                ),
                EventDraft(
                    type="attempt.start_requested",
                    task_id="T100",
                    revision=1,
                    attempt="a1",
                    data={
                        "attempt": "a1",
                        "generation": 1,
                        "session_name": "t100-a1-g1",
                        "purpose": "dispatch",
                        "controller": "orch-1",
                        "adapter": "copilot-app",
                        "launch_options": {
                            "mode": "interactive",
                            "model": "gpt-6.3-astra",
                            "reasoning_effort": "high",
                        },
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
        a99 = conn.execute(
            "SELECT worker_model, worker_effort FROM attempts WHERE task_id = 'T099'"
        ).fetchone()
        a100 = conn.execute(
            "SELECT worker_model, worker_effort FROM attempts WHERE task_id = 'T100'"
        ).fetchone()
        sp = conn.execute("SELECT model, effort FROM spares WHERE spare_id = 'S1'").fetchone()
    # Legacy Claude attempt has no model recorded; legacy Copilot recovers from launch_options.
    assert a99["worker_model"] is None
    assert a100["worker_model"] == "gpt-6.3-astra"
    assert a100["worker_effort"] == "high"
    assert sp["model"] == "gpt-6.3-astra"
    assert sp["effort"] == "high"

    # Full rollback drill (DN051 §4): enable -> set task override -> clear override -> remove
    # model_guidance from config -> verify version mismatch raises rebuild_required -> rebuild.
    h.run(
        "config_change",
        ops=[{"op": "set", "path": "model_guidance", "value": guidance.default_gpt_preset()}],
        reason="enable before rollback drill",
    )
    h.register("T101", kind="code", worker={"model": "gemini-4-neon", "effort": "medium"})
    h.run(
        "task_update",
        task_id="T101",
        goal="cleared",
        acceptance=["a"],
        worker={},
        user_source=h.source("T101", 1, "change", "清覆盖准备降级"),
    )
    assert guidance.worker_overrides(h.task("T101")) == {}
    cfg = json.loads(home.path(CONFIG_FILE).read_text(encoding="utf-8"))
    cfg.pop("model_guidance", None)
    _write_config(home, cfg)
    assert load_config(home).valid
    assert load_config(home).get("model_guidance.enabled") is False

    # Version mismatch detection: a projection stamped with v11 triggers rebuild_required on v12,
    # and rebuilding restores full readability. (True downgrade onto v11 code is verified in an
    # isolated checkout of commit f7913d2; see T524 report.)
    import contextlib  # noqa: PLC0415

    with contextlib.closing(sqlite3.connect(home.path("cache/state.sqlite"))) as raw_conn:
        raw_conn.execute(
            "UPDATE meta SET value = ? WHERE key = 'reducer_version'", (str(REDUCER_VERSION - 1),)
        )
        raw_conn.commit()
    with pytest.raises(TswError) as mismatch, h.ledger.view():
        pass
    assert mismatch.value.details["reason"] == "rebuild_required"
    h.ledger.rebuild()
    assert h.task("T101")["worker"] == "{}"


@pytest.mark.use_case("UC-GUIDE-001")
def test_both_hosts_render_orchestrate_skill_with_model_switch_and_guidance(home: Home) -> None:
    """Both Claude Code and Copilot rendered orchestrate skills include shared DN051 guidance."""
    from tsw.plugins import registry  # noqa: PLC0415

    for host_name, rel_path in (
        ("claude-code", ".claude/skills/tsw-orchestrate/SKILL.md"),
        ("copilot", ".github/skills/tsw-orchestrate/SKILL.md"),
    ):
        host_home = Home(home.root / host_name)
        host_home.root.mkdir(parents=True, exist_ok=True)
        host_home.path("config").mkdir(parents=True, exist_ok=True)
        host_home.path("config/task-steward.json").write_text(
            json.dumps(dict(registry.host(host_name).default_config())),
            encoding="utf-8",
        )
        registry.host(host_name).render_instructions(host_home)
        skill = host_home.path(rel_path).read_text(encoding="utf-8")
        assert "worker.model" in skill
        assert "tsw review guidance" in skill
