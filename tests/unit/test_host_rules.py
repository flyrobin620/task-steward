"""The guard rules' pure parts (CC008 §3, decision 0008): tsw's own paths, judged by path alone."""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tsw.config import EffectiveConfig
from tsw.guard import rules as rules_mod
from tsw.guard.actions import Decision, HookEvent, ToolCall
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
from tsw.host.identity import (
    MAIN_SESSION_CLI_COMMANDS,
    Identity,
    resolve_path,
    strip_win_extended_prefix,
    within,
)
from tsw.hosts.claude_code.hooks import tool_call
from tsw.machine.guards import extra_repo_ids, repo_delivery
from tsw.plugins import registry
from tsw.plugins.words import using
from tsw.storage.fs import FsStorage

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
    assert disabled_rules(_config(guardrails={"disabled": ["CC-B1"]})) == frozenset({"CC-B1"})
    assert disabled_rules(_config(guardrails={"disabled": "CC-B1"})) == frozenset()
    # A configuration with a problem, or the machine-local file, switches nothing off.
    mixed = EffectiveConfig(
        values={"guardrails": {"disabled": ["CC-B1", "CC-B8"]}},
        sources={"guardrails.disabled": "config"},
        problems=["guardrails.disabled: CC-B8 不可关闭"],
        warnings=[],
    )
    assert disabled_rules(mixed) == frozenset()
    local = EffectiveConfig(
        values={"guardrails": {"disabled": ["CC-B1"]}},
        sources={"guardrails.disabled": "local"},
        problems=[],
        warnings=[],
    )
    assert disabled_rules(local) == frozenset()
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


# ---------------------------------------------------------------------- paths (CP008 §3.2)


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("\\\\?\\C:\\data\\x", "C:\\data\\x"),
        ("//?/C:/data/x", "C:/data/x"),
        ("\\\\?\\UNC\\server\\share\\x", "\\\\server\\share\\x"),
        ("\\\\?\\unc\\server\\share", "\\\\server\\share"),
        ("//?/UNC/server/share/x", "//server/share/x"),
        ("C:\\data\\x", "C:\\data\\x"),
        ("\\\\server\\share\\x", "\\\\server\\share\\x"),
        ("relative/x", "relative/x"),
    ],
)
def test_extended_length_prefixes_are_removed(raw: str, clean: str) -> None:
    assert strip_win_extended_prefix(raw) == clean


@pytest.fixture
def touched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What a hook did besides path arithmetic: opened SQLite, took a storage lock (the
    ledger's ``commit.lock``), loaded the configuration or made a ledger."""
    used: list[str] = []

    def spy(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            used.append(name)
            return real(*args, **kwargs)

        return call

    monkeypatch.setattr(sqlite3, "connect", spy("sqlite", sqlite3.connect))
    monkeypatch.setattr(FsStorage, "lock", spy("lock", FsStorage.lock))
    monkeypatch.setattr(rules_mod, "load_config", spy("config", rules_mod.load_config))
    monkeypatch.setattr(rules_mod, "Ledger", spy("ledger", rules_mod.Ledger))
    return used


def _edit(home: Home, target: str, cwd: Path, host: str = "claude-code") -> Decision | None:
    call = ToolCall(kind="write", tool="Write", target=target)
    hook = HookEvent(kind="pre_tool", name="PreToolUse", cwd=cwd, tool=call)
    return rules_mod.Rules(home, {}, registry.host(host)).run(hook)


def _rule(decision: Decision | None) -> str | None:
    if decision is None:
        return None
    assert decision.kind == "deny"
    return decision.text.split(" ", 1)[0]


def test_edits_are_judged_by_path_whatever_its_spelling(tmp_path: Path, touched: list[str]) -> None:
    home = Home(tmp_path / "home")
    worktree = tmp_path / "wt" / "repo"
    worktree.mkdir(parents=True)
    ledger = str(home.root / "ledger" / "events" / "x.jsonl")
    # Outside the data directory: nothing but path arithmetic, not even the configuration.
    for target, cwd in (
        (str(worktree / "CLAUDE.md"), worktree),
        (str(worktree / ".claude" / "settings.json"), worktree),
        (str(worktree / ".claude" / "settings.local.json"), worktree),
        ("src/a.py", worktree),
        ("\\\\?\\" + str(worktree / "a.py"), worktree),
        ("../outside.md", home.root),
    ):
        assert _edit(home, target, cwd) is None, target
    assert touched == []
    # Inside: the same file however it is spelled.
    spellings = [ledger, "\\\\?\\" + ledger, "ledger/events/x.jsonl"]
    if sys.platform == "win32":
        spellings += [ledger.upper(), ledger.replace("\\", "/")]
    for target in spellings:
        assert _rule(_edit(home, target, home.root)) == "CC-B1", target
    claude_md = "\\\\?\\" + str(home.root / "CLAUDE.md")
    assert _rule(_edit(home, claude_md, worktree)) == "CC-B2"
    # One configuration read per hook, and still no SQLite, lock or ledger.
    assert set(touched) == {"config"}
    assert touched.count("config") == len(spellings) + 1


def _link(link: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x", encoding="utf-8")
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as exc:  # Windows without the symlink privilege
        pytest.skip(f"symbolic links are not available here: {exc}")


@pytest.mark.parametrize(
    ("relative", "rule"),
    [
        ("ledger/events/x.jsonl", "CC-B1"),
        ("cache/state.sqlite", "CC-B1"),
        ("CLAUDE.md", "CC-B2"),
        (".claude/settings.local.json", "CC-B2"),
        (".claude/skills/x/SKILL.md", "CC-B2"),
        ("work/T001/a1/notes.md", None),
    ],
)
def test_a_link_of_any_name_is_judged_by_where_it_points(
    tmp_path: Path, touched: list[str], relative: str, rule: str | None
) -> None:
    home = Home(tmp_path / "home")
    link = tmp_path / "wt" / "foo.txt"
    _link(link, home.root / relative)
    assert _rule(_edit(home, str(link), tmp_path / "wt")) == rule
    assert "sqlite" not in touched and "lock" not in touched and "ledger" not in touched
    claude = registry.host("claude-code")
    assert (owned_top(home, link, claude) is not None) is (rule is not None)


def test_a_link_to_a_copilot_generated_file_is_caught_too(tmp_path: Path) -> None:
    home = Home(tmp_path / "home")
    link = tmp_path / "wt" / "notes.md"
    _link(link, home.root / "AGENTS.md")
    assert _rule(_edit(home, str(link), tmp_path / "wt", host="copilot")) == "CC-B2"
    assert resolve_path(link) == resolve_path(home.root / "AGENTS.md")


# ---------------------------------------------------------------------- host control tools


CALLS = {
    "start_session": ToolCall(kind="start_session", tool="create_session", name="x", project="p"),
    "timer": ToolCall(kind="timer", tool="save_session_automation", prompt="run"),
    "ask_user": ToolCall(kind="ask_user", tool="ask_user"),
    "answer_peer_input": ToolCall(kind="answer_peer_input", tool="answer_session_input"),
    "create_pr": ToolCall(kind="create_pr", tool="create_pull_request"),
}
ROLES: dict[str, dict[str, Any]] = {
    "orchestrator": {"role": "orchestrator"},
    "worker": {"role": "worker", "task_id": "T001", "attempt": "a1", "phase": "live"},
    "routine": {"role": "routine", "attempt": "routine-g1"},
    "revoked": {"role": "revoked", "task_id": "T001", "attempt": "a1", "phase": "closed"},
    "pending worker": {"role": "none", "pending": True, "pending_role": "worker"},
    "pending routine": {"role": "none", "pending": True, "pending_role": "routine"},
    "spare": {"role": "spare", "spare_id": "S1"},
    "none": {"role": "none"},
}
# CP008 §3.2 on a host that marks its timers (Copilot): the rule each role meets, None to allow.
MATRIX = {
    "orchestrator": ("CC-B9", None, "CC-B15", "CC-B13", None),
    "worker": (None, "CC-B8", None, "CC-B13", "CC-B14"),
    "routine": ("CC-B11", None, "CC-B11", "CC-B13", "CC-B14"),
    "revoked": ("CC-B10", "CC-B10", None, "CC-B13", "CC-B14"),
    "pending worker": ("CC-B10", "CC-B10", None, None, "CC-B14"),
    "pending routine": ("CC-B10", "CC-B10", None, None, "CC-B14"),
    "spare": ("CC-B10", "CC-B10", None, None, "CC-B14"),
    "none": (None, None, None, None, None),
}


@pytest.mark.use_case("UC-HOST-015")
@pytest.mark.parametrize("role", list(MATRIX))
def test_each_role_meets_the_rule_cp008_names_for_each_control_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    home = Home(tmp_path / "home")
    who = Identity(session_id="s-1", cwd=tmp_path, **ROLES[role])

    def identity(self: rules_mod.Rules) -> Identity:
        return who

    monkeypatch.setattr(rules_mod.Rules, "identity", identity)
    found: list[str | None] = []
    for call in CALLS.values():
        hook = HookEvent(kind="pre_tool", name="preToolUse", cwd=tmp_path, tool=call)
        found.append(_rule(rules_mod.Rules(home, {}, registry.host("copilot")).run(hook)))
    assert tuple(found) == MATRIX[role], role
