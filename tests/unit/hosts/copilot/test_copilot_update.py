"""Copilot self-update: ``reload_mcp`` capability, config derivation, plan & steps (CP030)."""

from __future__ import annotations

from typing import Any

import pytest

from tsw.config import DEFAULTS, load_config
from tsw.home import Home
from tsw.host import self_update as su
from tsw.host import update_plan as up
from tsw.hosts.claude_code import ClaudeCode
from tsw.hosts.copilot import Copilot

pytestmark = pytest.mark.use_case("UC-HOST-009")

AGENTS_OLD = 'X = 1\nAGENTS_MD = """# 数据目录\n- 回复用户使用{language}。\n"""\n'
AGENTS_NEW_TEMPLATE = 'X = 1\nAGENTS_MD = """# 数据目录\n- 新增说明。\n"""\n'
AGENTS_NEW_CODE = 'X = 2\nAGENTS_MD = """# 数据目录\n- 新增说明。\n"""\n'


def _state(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "render": {"commit": "old"},
        "plugin": {"installed": True, "current": True, "copies": []},
        "dashboard": {"installed": False},
        "host_rules": [],
        "running": ["old"],
    }
    state.update(overrides)
    return state


def test_host_capabilities_and_config_validation_for_reload_mcp(home: Home) -> None:
    assert Copilot().capabilities().mcp_reload is True
    assert ClaudeCode().capabilities().mcp_reload is False

    # Claude Code rejects reload_mcp and keeps restart_host by default.
    claude_default = load_config(home, main_layer={"version": 1})
    assert claude_default.valid
    assert claude_default.get("update.reload") == "restart_host"
    claude_bad = load_config(home, main_layer={"version": 1, "update": {"reload": "reload_mcp"}})
    assert not claude_bad.valid
    assert any(p.startswith("update.reload:") for p in claude_bad.problems)

    # Copilot derives reload_mcp when update.reload is omitted (legacy data directories).
    copilot_base = {
        "version": 1,
        "plugins": {"host_integration": "copilot", "sessions": ["copilot-app", "copilot-cli"]},
        "roles": {
            "orchestrator": {"session": "copilot-app", "model": "gpt-6.1-sol"},
            "worker": {"session": "copilot-app", "model": "gpt-6.1-sol"},
            "routine": {"session": "copilot-app", "model": "gpt-6.1-sol"},
            "reviewer": {
                "session": "copilot-cli",
                "fallback_session": None,
                "model": "claude-opus-5-5",
            },
        },
        "scheduling": {"prestart": {"enabled": False}, "spare": {"enabled": False, "count": 0}},
        "update": {"auto_on_app_close": False},
    }
    derived = load_config(home, main_layer=copilot_base)
    assert derived.valid, derived.problems
    assert derived.get("update.reload") == "reload_mcp"
    assert derived.sources["update.reload"] == "derived"

    # Explicit restart_host on Copilot is respected.
    explicit = load_config(
        home,
        main_layer={
            **copilot_base,
            "update": {"auto_on_app_close": False, "reload": "restart_host"},
        },
    )
    assert explicit.valid, explicit.problems
    assert explicit.get("update.reload") == "restart_host"
    assert explicit.sources["update.reload"] == "config"


def test_copilot_hooks_module_needs_no_mcp_reload() -> None:
    assert "tsw/hosts/copilot/hooks.py" in up.NOT_IN_MCP
    assert up.needs_reload({"runtime": ["tsw/hosts/copilot/hooks.py"]}) == []


def test_agents_md_template_only_change_is_instructions_for_copilot_only() -> None:
    found_copilot = up.categorize(
        ["tsw/hosts/copilot/integration.py"],
        lambda side, _path: AGENTS_OLD if side == "from" else AGENTS_NEW_TEMPLATE,
        host=Copilot(),
    )
    assert found_copilot == {
        "rendered": ["tsw/hosts/copilot/integration.py"],
        "instructions": ["tsw/hosts/copilot/integration.py"],
    }
    # Code + template change keeps runtime.
    both = up.categorize(
        ["tsw/hosts/copilot/integration.py"],
        lambda side, _path: AGENTS_OLD if side == "from" else AGENTS_NEW_CODE,
        host=Copilot(),
    )
    assert "runtime" in both and "instructions" in both
    # Claude Code does not treat AGENTS_MD as its instructions.
    found_claude = up.categorize(
        ["tsw/hosts/copilot/integration.py"],
        lambda side, _path: AGENTS_OLD if side == "from" else AGENTS_NEW_TEMPLATE,
        host=ClaudeCode(),
    )
    assert "instructions" not in found_claude


def test_reload_mcp_actions_do_not_recommend_terminal_and_warn_on_hooks() -> None:
    cfg = {**DEFAULTS, "update": {"reload": "reload_mcp", "instructions": "compact"}}
    planned = up.actions(
        {"runtime": ["tsw/ledger.py"], "rendered": ["tsw/host/update_skill.md"]},
        config=cfg,
        state=_state(),
        to="new",
        host=Copilot(),
        skills_dir=".github/skills",
    )
    by_name = {a["action"]: a for a in planned}
    assert ".github/skills/<名>/SKILL.md" in by_name["reread_skills"]["how"]
    reload = by_name["reload"]
    assert reload["mode"] == "reload_mcp" and reload["who"] == "user" and reload["pending"]
    assert "/mcp reload" in reload["how"]
    assert "hooks_changed" not in reload
    assert up.terminal_advice(planned)["recommended"] is False

    # Hooks wiring changed alongside runtime: hooks_changed=True, still no terminal required.
    with_hooks = up.actions(
        {"runtime": ["tsw/hosts/copilot/install.py"], "rendered": ["tsw/hosts/copilot/install.py"]},
        config=cfg,
        state=_state(),
        to="new",
        host=Copilot(),
        skills_dir=".github/skills",
    )
    reload_h = next(a for a in with_hooks if a["action"] == "reload")
    assert reload_h["hooks_changed"] is True
    assert "新建会话自动生效" in reload_h["how"]
    assert up.terminal_advice(with_hooks)["recommended"] is False

    # Hooks wiring differs alone (no reload files): non-blocking hooks_notice.
    hooks_only = up.actions(
        {},
        config=cfg,
        state=_state(
            render={"commit": "new"},
            running=["new"],
            plugin={
                "installed": True,
                "current": False,
                "copies": [{"path": "hooks", "current": False, "differs": ["hooks"]}],
            },
        ),
        to="new",
        host=Copilot(),
        skills_dir=".github/skills",
    )
    notice = next(a for a in hooks_only if a["action"] == "hooks_notice")
    assert notice["manual"] is True and notice["pending"] is False
    assert "新建会话自动生效" in notice["how"]
    assert up.terminal_advice(hooks_only)["recommended"] is False


def test_ledger_rebuild_still_recommends_terminal_under_reload_mcp() -> None:
    cfg = {**DEFAULTS, "update": {"reload": "reload_mcp", "instructions": "compact"}}
    planned = up.actions(
        {"projection": ["tsw/projection.py"], "runtime": ["tsw/projection.py"]},
        config=cfg,
        state=_state(preview=True, projection="readable"),
        to="new",
        host=Copilot(),
        skills_dir=".github/skills",
    )
    advice = up.terminal_advice(planned)
    assert advice["recommended"] is True
    assert advice["reasons"] == ["ledger_rebuild"]


def test_instructions_reload_falls_back_to_compact_under_reload_mcp() -> None:
    cfg = {**DEFAULTS, "update": {"reload": "reload_mcp", "instructions": "reload"}}
    planned = up.actions(
        {"instructions": ["tsw/hosts/copilot/integration.py"]},
        config=cfg,
        state=_state(render={"commit": "new"}, running=["old"]),
        to="new",
        host=Copilot(),
        skills_dir=".github/skills",
    )
    inst = next(a for a in planned if a["action"] == "instructions")
    assert inst["mode"] == "compact" and inst["manual"] is True and not inst["pending"]


def test_runtime_and_instructions_together_emit_both_under_reload_mcp() -> None:
    cfg = {**DEFAULTS, "update": {"reload": "reload_mcp", "instructions": "compact"}}
    planned = up.actions(
        {
            "runtime": ["tsw/ledger.py"],
            "instructions": ["tsw/hosts/copilot/integration.py"],
        },
        config=cfg,
        state=_state(),
        to="new",
        host=Copilot(),
        skills_dir=".github/skills",
    )
    by_name = {a["action"]: a for a in planned}
    assert by_name["reload"]["mode"] == "reload_mcp" and by_name["reload"]["pending"] is True
    assert (
        by_name["instructions"]["mode"] == "compact" and by_name["instructions"]["manual"] is True
    )
    assert up.terminal_advice(planned)["recommended"] is False

    # Under restart_host (Claude Code), instructions stay covered by reload alone.
    planned_claude = up.actions(
        {"runtime": ["tsw/ledger.py"], "instructions": ["tsw/host/claude_code.py"]},
        config=DEFAULTS,
        state=_state(),
        to="new",
        host=ClaudeCode(),
    )
    assert "reload" in {a["action"] for a in planned_claude}
    assert "instructions" not in {a["action"] for a in planned_claude}


@pytest.mark.use_case("UC-HOST-010")
def test_self_update_session_steps_for_reload_mcp_and_rebuild() -> None:
    steps = su._session_steps(
        {"reload": {"action": "reload", "mode": "reload_mcp", "pending": True}},
        rebuilt=False,
    )
    assert len(steps) == 1 and "/mcp reload" in steps[0] and "完全退出" not in steps[0]

    steps_both = su._session_steps(
        {
            "reload": {"action": "reload", "mode": "reload_mcp", "pending": True},
            "instructions": {"action": "instructions", "mode": "compact", "manual": True},
        },
        rebuilt=False,
    )
    assert len(steps_both) == 2
    assert "/mcp reload" in steps_both[0] and "/compact" in steps_both[1]

    steps_hooks = su._session_steps(
        {
            "reload": {
                "action": "reload",
                "mode": "reload_mcp",
                "pending": True,
                "hooks_changed": True,
            }
        },
        rebuilt=False,
    )
    assert len(steps_hooks) == 1
    assert "/mcp reload" in steps_hooks[0] and "新建会话自动生效" in steps_hooks[0]

    steps_rebuilt = su._session_steps(
        {
            "reload": {"action": "reload", "mode": "reload_mcp", "pending": True},
            "instructions": {"action": "instructions", "mode": "compact", "manual": True},
        },
        rebuilt=True,
    )
    assert len(steps_rebuilt) == 1
    assert "完全退出并重新打开" in steps_rebuilt[0]
    assert not any("/compact" in step for step in steps_rebuilt)
