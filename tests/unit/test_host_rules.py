"""The guard rules' pure parts (CC008 §3, decision 0008): tsw's own paths, judged by path alone."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from tsw.config import EffectiveConfig
from tsw.guard.rules import (
    CONTROL_TOOLS,
    SETTINGS,
    TSW_OWNED,
    disabled_rules,
    owned_reason,
    owned_top,
    tsw_owned_path,
    worker_start_text,
)
from tsw.home import Home
from tsw.host.identity import MAIN_SESSION_CLI_COMMANDS, Identity, within
from tsw.hosts.claude_code.hooks import tool_call
from tsw.machine.guards import extra_repo_ids, repo_delivery
from tsw.plugins import registry
from tsw.plugins.words import using

pytestmark = pytest.mark.use_case("UC-HOST-002")


def _config(**values: object) -> EffectiveConfig:
    return EffectiveConfig(values=dict(values), sources={}, problems=[], warnings=[])


def test_within_is_path_aware(tmp_path: Path) -> None:
    root = tmp_path / "wt"
    assert within(root, root)
    assert within(root / "a" / "b.txt", root)
    assert not within(tmp_path / "wt2" / "x", root)
    assert not within(tmp_path, root)


def test_tsw_owned_paths(tmp_path: Path) -> None:
    home = Home(tmp_path / "home")
    claude = registry.host("claude-code")
    for top in TSW_OWNED:
        assert owned_top(home, home.root / top / "x.json", claude) == top
    assert tsw_owned_path(home, home.root / "ledger" / "events" / "x.jsonl")
    assert tsw_owned_path(home, home.root / "views" / "STATUS.html")
    assert not tsw_owned_path(home, home.root / "work" / "T001" / "a1" / "r.md")
    # Only the data directory's own: the same names anywhere else are the user's.
    assert owned_top(home, tmp_path / "repo" / "ledger" / "x.jsonl", claude) is None
    assert owned_top(home, tmp_path / "homework" / "config" / "x.json", claude) is None


@pytest.mark.parametrize(
    ("relative", "owned"),
    [
        ("CLAUDE.md", True),
        (".claude/settings.json", True),
        (".claude/settings.local.json", True),
        (".claude/skills/tsw-orchestrate/SKILL.md", True),
        (".claude/skills/gh-account/SKILL.md", True),
        # Not generated at the root: the user's own files and every worker's directory.
        (".claude/notes.md", False),
        ("work/T001/a1/.claude/settings.json", False),
        ("work/T001/a1/repo/.claude/settings.local.json", False),
        ("work/T001/a1/CLAUDE.md", False),
        ("README.md", False),
    ],
)
def test_cc_b2_guards_only_the_claude_files_render_writes_at_the_root(
    tmp_path: Path, relative: str, owned: bool
) -> None:
    home = Home(tmp_path / "home")
    claude = registry.host("claude-code")
    assert (owned_top(home, home.root / relative, claude) == SETTINGS) is owned
    outside = tmp_path / "repo" / relative
    assert owned_top(home, outside, claude) is None


@pytest.mark.parametrize(
    ("relative", "owned"),
    [
        ("AGENTS.md", True),
        (".github/skills/tsw-orchestrate/SKILL.md", True),
        ("copilot/plugin/hooks.json", True),
        ("copilot/plugin/mcp.json", True),
        ("work/T001/a1/AGENTS.md", False),
        ("work/T001/a1/.github/skills/x/SKILL.md", False),
        (".github/workflows/ci.yml", False),
    ],
)
def test_cc_b2_guards_only_the_copilot_files_render_writes_at_the_root(
    tmp_path: Path, relative: str, owned: bool
) -> None:
    home = Home(tmp_path / "home")
    copilot = registry.host("copilot")
    assert (owned_top(home, home.root / relative, copilot) == SETTINGS) is owned
    assert owned_top(home, tmp_path / "repo" / relative, copilot) is None


def test_every_refusal_names_its_rule() -> None:
    for top in TSW_OWNED:
        assert owned_reason(top).startswith("CC-B1 ")
    assert "config_change" in owned_reason("config")
    assert "submit" in owned_reason("runs")
    with using(registry.host("claude-code")):
        assert owned_reason(SETTINGS).startswith("CC-B2 ")
        assert "tsw host render" in owned_reason(SETTINGS)


def test_guardrails_disabled_switches_off_only_cc_b1_and_cc_b2(tmp_path: Path) -> None:
    home = Home(tmp_path / "home")
    claude = registry.host("claude-code")
    ledger = home.root / "ledger" / "events" / "x.jsonl"
    settings = home.root / ".claude" / "settings.json"
    assert disabled_rules(_config()) == frozenset()
    listed = _config(guardrails={"disabled": ["CC-B1", "CC-B8", "CC-B13", "nope"]})
    assert disabled_rules(listed) == frozenset({"CC-B1"})
    assert disabled_rules(_config(guardrails={"disabled": "CC-B1"})) == frozenset()
    off = frozenset({"CC-B1"})
    assert owned_top(home, ledger, claude, off) is None
    assert owned_top(home, settings, claude, off) == SETTINGS
    off = frozenset({"CC-B2"})
    assert owned_top(home, settings, claude, off) is None
    assert owned_top(home, ledger, claude, off) == "ledger"


def test_the_worker_instructions_copy_is_tsw_owned(tmp_path: Path) -> None:
    home = Home(tmp_path / "home")
    copy = home.root / "roles" / "worker.md"
    assert tsw_owned_path(home, copy)
    reason = owned_reason(owned_top(home, copy) or "")
    assert "plugin/roles/" in reason and "tsw host render" in reason


@pytest.mark.use_case("UC-HOST-007")
def test_the_worker_start_text_is_only_about_the_session(tmp_path: Path) -> None:
    home = Home(tmp_path / "home")
    root = tmp_path / "home" / "work" / "T001" / "a1"
    who = Identity(
        role="worker",
        session_id="w-1",
        cwd=root,
        task_id="T001",
        attempt="a1",
        phase="live",
        brief_path="runs/T001/a1/brief.md",
        writable_roots=(root,),
    )
    text = worker_start_text(who, home)
    assert "T001" in text and "runs/T001/a1/brief.md" in text and str(root) in text
    assert "提示语开头" in text and "roles" in text and "待命中" not in text
    assert "待命中" in worker_start_text(replace(who, phase="standby"), home)
    waiting = worker_start_text(replace(who, brief_path=None), home)
    assert "还没有任务书" in waiting and "不要开始工作" in waiting


@pytest.mark.use_case("UC-HOST-008")
def test_host_render_is_left_to_the_command_line(tmp_path: Path) -> None:
    """Only the main session may run ``tsw host render`` in a session: the command line decides
    (``_check_main_session_command``, CC030 §2); the PreToolUse hook no longer reads shell
    commands (decision 0008), so a Bash call is none of the tools it decides on."""
    del tmp_path
    assert "host render" in MAIN_SESSION_CLI_COMMANDS
    for command in ("tsw host render", "python -m tsw host render", "tsw task accept T001"):
        call = tool_call("Bash", {"command": command})
        assert call.kind == "other" and call.kind not in CONTROL_TOOLS
    assert tool_call("PowerShell", {"command": "tsw host render"}).kind == "other"


@pytest.mark.use_case("UC-MULTIREPO-001")
def test_each_repository_of_a_task_has_its_own_delivery_authorization() -> None:
    """What the brief writes per repository and G-SUBMIT checks for ``extra_merges``
    (DN039 §1): the task's extra repositories as recorded, each with its own authorization."""
    config = _config(
        repositories={
            "demo": {"delivery": {"push": True, "create_pr": True, "merge": True}},
            "my.deck": {"delivery": {"push": False, "create_pr": False, "merge": True}},
            "misc": {},
        }
    )
    assert extra_repo_ids({"extra_repos": '["my.deck", "misc"]'}) == ["my.deck", "misc"]
    assert extra_repo_ids({"extra_repos": None}) == []
    assert extra_repo_ids({}) == []
    assert repo_delivery(config, "my.deck") == {"push": False, "create_pr": False, "merge": True}
    assert repo_delivery(config, "misc") == {}
    assert repo_delivery(config, "unknown") == {}
    assert repo_delivery(config, None) == {}
