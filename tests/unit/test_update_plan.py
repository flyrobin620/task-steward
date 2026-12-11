"""The self-update's category rules and actions (DN030 §1, CC030 §1.3; T283)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tsw.config import DEFAULTS
from tsw.host import update_plan as up
from tsw.host import workdeck

pytestmark = pytest.mark.use_case("UC-HOST-009")

CLAUDE_CODE_OLD = 'X = 1\nCLAUDE_MD = """# 数据目录\n- 回复用户使用{language}。\n"""\n'
CLAUDE_CODE_NEW = 'X = 2\nCLAUDE_MD = """# 数据目录\n- 先读 tsw-update。\n"""\n'


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("docs/design/DN006-plugin-layer.md", ["docs"]),
        ("tests/unit/test_x.py", ["docs"]),
        ("tools/gate.py", ["docs"]),
        (".github/workflows/ci.yml", ["docs"]),
        ("README.md", ["docs"]),
        ("README.html", ["docs"]),
        ("pyproject.toml", ["install"]),
        ("setup.ps1", ["install"]),
        ("tsw/setup/steps.py", ["install"]),
        ("plugin/setup/prereq.ps1", ["plugin"]),
        ("plugin/skills/setup/SKILL.md", ["plugin"]),
        ("plugin/roles/worker.md", ["rendered"]),
        ("plugin/hooks/hooks.json", ["plugin"]),
        ("plugin/bin/tsw_launch.py", ["plugin"]),
        ("tsw/host/orchestrate_skill.md", ["rendered"]),
        ("tsw/host/update_skill.md", ["rendered"]),
        ("tsw/host/demo_skill.md", ["rendered"]),
        ("tsw/host/claude_code.py", ["rendered", "runtime", "dashboard"]),
        ("tsw/roles.py", ["rendered", "runtime", "dashboard"]),
        ("tsw/ledger.py", ["runtime", "dashboard"]),
        ("tsw/cli.py", ["runtime", "dashboard"]),
        ("tsw/host/status.css", ["runtime", "dashboard"]),
    ],
)
def test_each_path_has_its_categories(path: str, expected: list[str]) -> None:
    assert up.classify(path) == expected


def test_version_constants_and_the_claude_md_template_decide_by_content() -> None:
    texts = {
        ("from", "tsw/projection.py"): "REDUCER_VERSION = 5\n",
        ("to", "tsw/projection.py"): "REDUCER_VERSION = 6\n",
        ("from", "tsw/context/index.py"): "SCHEMA_VERSION = 1\n",
        ("to", "tsw/context/index.py"): "SCHEMA_VERSION = 1\n# comment\n",
        ("from", "tsw/host/claude_code.py"): CLAUDE_CODE_OLD,
        ("to", "tsw/host/claude_code.py"): CLAUDE_CODE_NEW,
    }
    found = up.categorize(
        ["tsw/projection.py", "tsw/context/index.py", "tsw/host/claude_code.py", "docs/a.md"],
        lambda side, path: texts.get((side, path)),
    )
    assert found["projection"] == ["tsw/projection.py"]
    assert "index" not in found  # the version did not change
    assert found["instructions"] == ["tsw/host/claude_code.py"]
    assert found["docs"] == ["docs/a.md"]
    # Categories come in the order their actions run.
    assert list(found) == [c for c in up.CATEGORIES if c in found]


def test_an_unchanged_template_is_not_an_instructions_change() -> None:
    found = up.categorize(
        ["tsw/host/claude_code.py"],
        lambda side, path: (
            CLAUDE_CODE_OLD.replace("X = 1", "X = 3") if side == "to" else CLAUDE_CODE_OLD
        ),
    )
    assert "instructions" not in found
    assert up.claude_md_template(CLAUDE_CODE_OLD) == "# 数据目录\n- 回复用户使用{language}。\n"
    assert up.constant(None, "X") is None and up.constant("Y = 1\n", "X") is None


def test_only_the_mcp_servers_code_and_the_plugin_need_a_reload() -> None:
    categories = {
        "runtime": ["tsw/cli.py", "tsw/host/guard.py", "tsw/ledger.py"],
        "plugin": ["plugin/hooks/hooks.json"],
    }
    assert up.needs_reload(categories) == ["tsw/ledger.py", "plugin/hooks/hooks.json"]
    assert up.needs_reload({"runtime": ["tsw/cli.py"]}) == []


def test_task_ids_come_from_commit_subjects() -> None:
    subjects = [
        "host: the main session may run tsw host render (T282) (#48)",
        "host: flow lines (T278 r4) (#46)",
        "docs: T01 and T28 are transitions, T282 again",
    ]
    assert up.task_ids(subjects) == ["T282", "T278"]


def test_auto_mode_rules_are_missing_or_outdated() -> None:
    wanted = ["A Rule: new text", "B Rule: text", "C Rule: text"]
    allowed = ["A Rule: old text", "B Rule: text"]
    assert up.missing_rules(allowed, wanted) == [
        {"rule": "A Rule", "state": "outdated"},
        {"rule": "C Rule", "state": "missing"},
    ]


def _state(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "render": {"commit": "old"},
        "plugin": {"installed": True, "current": True},
        "dashboard": {"installed": True, "commit": "old"},
        "host_rules": [],
        "running": ["old"],
    }
    state.update(overrides)
    return state


def test_actions_run_in_order_with_impact_and_who() -> None:
    categories = {
        "projection": ["tsw/projection.py"],
        "rendered": ["tsw/host/orchestrate_skill.md"],
        "runtime": ["tsw/projection.py"],
        "dashboard": ["tsw/projection.py"],
    }
    planned = up.actions(categories, config=DEFAULTS, state=_state(), to="new")
    assert [a["action"] for a in planned] == [
        "ledger_rebuild",
        "render",
        "reread_skills",
        "dashboard_restart",
        "reload",
    ]
    by_name = {a["action"]: a for a in planned}
    assert by_name["ledger_rebuild"]["impact"] == "blocking"
    assert by_name["reread_skills"]["skills"] == ["tsw-orchestrate"]
    reload = by_name["reload"]
    assert (reload["mode"], reload["who"], reload["impact"]) == ("restart_host", "user", "session")
    assert by_name["reread_skills"]["manual"] is True
    # Re-reading cannot be seen in any state: the main session confirms it, it is never pending.
    assert [a["action"] for a in planned if a["pending"]] == [
        "ledger_rebuild",
        "render",
        "dashboard_restart",
        "reload",
    ]


def test_new_session_reload_is_the_main_sessions_own_step() -> None:
    config = {**DEFAULTS, "update": {"reload": "new_session", "instructions": "compact"}}
    planned = up.actions(
        {"plugin": ["plugin/hooks/hooks.json"]}, config=config, state=_state(), to="new"
    )
    reload = next(a for a in planned if a["action"] == "reload")
    assert (reload["mode"], reload["who"]) == ("new_session", "orchestrator")


@pytest.mark.parametrize(
    ("instructions", "mode", "who"),
    [
        ("compact", "compact", "user"),
        ("clear", "clear", "orchestrator"),
        ("reload", "restart_host", "user"),
    ],
)
def test_instructions_without_a_reload_follow_the_configuration(
    instructions: str, mode: str, who: str
) -> None:
    config = {**DEFAULTS, "update": {"reload": "restart_host", "instructions": instructions}}
    categories = {"instructions": ["tsw/host/claude_code.py"], "runtime": ["tsw/cli.py"]}
    planned = up.actions(categories, config=config, state=_state(), to="new")
    step = next(a for a in planned if a["action"] == "instructions")
    assert (step["mode"], step["who"]) == (mode, who)
    assert not any(a["action"] == "reload" for a in planned)


def test_a_change_to_the_claude_md_template_alone_follows_update_instructions() -> None:
    """The real classification: only the template in claude_code.py changed (DN003 §3.6)."""
    texts = {"from": CLAUDE_CODE_OLD, "to": CLAUDE_CODE_OLD.replace("{language}", "{language}！")}
    found = up.categorize(["tsw/host/claude_code.py"], lambda side, path: texts[side])
    assert found == {
        "rendered": ["tsw/host/claude_code.py"],
        "instructions": ["tsw/host/claude_code.py"],
    }
    state = _state(render={"commit": "new"}, dashboard={"installed": False}, running=["old"])
    planned = up.actions(found, config=DEFAULTS, state=state, to="new")
    assert [(a["action"], a.get("mode"), a["pending"]) for a in planned] == [
        ("render", None, False),
        ("instructions", "compact", False),
    ]
    assert planned[1]["manual"] is True
    # The template and code together: the code needs a reload, which reloads the instructions.
    both = up.categorize(
        ["tsw/host/claude_code.py"],
        lambda side, path: CLAUDE_CODE_OLD if side == "from" else CLAUDE_CODE_NEW,
    )
    assert "runtime" in both and "instructions" in both
    assert [a["action"] for a in up.actions(both, config=DEFAULTS, state=state, to="new")][
        -1
    ] == "reload"


def test_a_reload_covers_changed_instructions() -> None:
    categories = {"instructions": ["tsw/host/claude_code.py"], "runtime": ["tsw/ledger.py"]}
    planned = up.actions(categories, config=DEFAULTS, state=_state(), to="new")
    assert [a["action"] for a in planned if a["impact"] == "session"] == ["reload"]


def test_nothing_is_pending_once_everything_runs_the_target() -> None:
    state = _state(
        render={"commit": "new"}, dashboard={"installed": True, "commit": "new"}, running=["new"]
    )
    assert up.actions({}, config=DEFAULTS, state=state, to="new") == []


def test_a_skill_only_update_verifies_once_rendered() -> None:
    state = _state(render={"commit": "new"}, dashboard={"installed": False}, running=["old"])
    planned = up.actions(
        {"rendered": ["tsw/host/orchestrate_skill.md"]}, config=DEFAULTS, state=state, to="new"
    )
    assert [(a["action"], a["pending"]) for a in planned] == [
        ("render", False),
        ("reread_skills", False),
    ]


def test_a_projection_that_cannot_be_read_asks_for_the_rebuild_first() -> None:
    state = _state(projection="rebuild_required", render={"commit": "new"}, running=["new"])
    planned = up.actions({}, config=DEFAULTS, state=state, to="new")
    assert planned[0]["action"] == "ledger_rebuild" and planned[0]["pending"]


def test_state_alone_still_asks_for_what_is_behind() -> None:
    state = _state(
        render={"commit": "old"},
        plugin={"installed": True, "current": False},
        dashboard={"installed": True, "commit": "old"},
        host_rules=[{"rule": "TaskSteward Worker Merge", "state": "outdated"}],
        running=["new"],
    )
    planned = up.actions({}, config=DEFAULTS, state=state, to="new")
    assert [a["action"] for a in planned] == [
        "render",
        "plugin_copy",
        "dashboard_restart",
        "host_rules",
    ]
    assert all(a["pending"] for a in planned)


def test_a_dashboard_that_is_not_installed_is_left_alone() -> None:
    state = _state(dashboard={"installed": False}, render={"commit": "new"}, running=["new"])
    assert (
        up.actions({"dashboard": ["tsw/host/status.py"]}, config=DEFAULTS, state=state, to="new")
        == []
    )


def test_a_rebuilt_projection_and_a_reinstall_are_not_pending() -> None:
    categories = {
        "projection": ["tsw/projection.py"],
        "install": ["pyproject.toml"],
        "package": ["pyproject.toml"],
    }
    state = _state(projection="readable", render={"commit": "new"}, running=["new"])
    planned = {
        a["action"]: a for a in up.actions(categories, config=DEFAULTS, state=state, to="new")
    }
    assert planned["ledger_rebuild"]["pending"] is False  # this code reads the projection
    assert planned["reinstall"]["pending"] is False and planned["reinstall"]["manual"] is True


@pytest.mark.use_case("UC-SETUP-003")
def test_the_demo_skill_is_a_rendered_skill() -> None:
    assert up.classify("tsw/host/demo_skill.md") == ["rendered"]
    assert up.SKILLS["tsw/host/demo_skill.md"] == "tsw-demo"


@pytest.mark.use_case("UC-HOST-010")
def test_the_users_own_steps_point_at_the_terminal_command_not_at_copying_a_hint() -> None:
    """T367: rules and a rebuild go to ``tsw host update``; nobody copies install-hint by hand."""
    state = _state(
        projection="rebuild_required",
        render={"commit": "new"},
        host_rules=[{"rule": "TaskSteward Worker Merge", "state": "outdated"}],
        running=["new"],
    )
    planned = {a["action"]: a for a in up.actions({}, config=DEFAULTS, state=state, to="new")}
    for name in ("ledger_rebuild", "host_rules"):
        assert "tsw host update" in planned[name]["how"]
        assert "install-hint" not in planned[name]["how"]
    assert planned["host_rules"]["who"] == "user"
    skill = (up.REPO_ROOT / "tsw" / "host" / "update_skill.md").read_text(encoding="utf-8")
    assert "不要让用户手工复制 `tsw host install-hint` 的输出" in skill
    assert "`terminal.recommended` 为 true" in skill
    assert "`tsw host update`（一条命令完成拉取" in skill  # the workdeck turn's way out


class _Record:
    """The parts of the install record ``workdeck_stale`` reads."""

    def __init__(self, data: dict[str, Any], steps: dict[str, Any]) -> None:
        self.data, self.steps = data, steps

    def get(self, key: str) -> Any:
        return self.data.get(key)

    def step(self, name: str) -> dict[str, Any]:
        return dict(self.steps.get(name) or {})


def test_an_older_workdeck_manifest_is_found_whichever_commit_changed_it(tmp_path: Path) -> None:
    """T368 review r7 F2: the recorded digest against the manifest made now, not the diff."""
    home, checkout = tmp_path / "data", tmp_path / "product"
    machine = {"python": "python", "checkout": str(checkout), "home": str(home)}
    current = workdeck.digest(workdeck.manifest(home, python="python", checkout=checkout))
    added = {"workdeck": {"added": True, "digest": current}}
    assert up.workdeck_stale(_Record(machine, added), tmp_path, connect=True) is False
    older = {"workdeck": {"added": True, "digest": "digest-of-the-manifest-without-files"}}
    assert up.workdeck_stale(_Record(machine, older), tmp_path, connect=True) is True
    # Not added by the install script, or no machine recorded: nothing of ours to replace.
    assert (
        up.workdeck_stale(_Record(machine, {"workdeck": {"digest": "x"}}), tmp_path, connect=True)
        is False
    )
    assert up.workdeck_stale(_Record({}, older), tmp_path, connect=True) is False
    # The user chose not to connect any more (or workdeck is gone): no reinstall that would skip
    # the step and leave the old digest, and the plugin is not turned back on (review r8 F3).
    assert up.workdeck_stale(_Record(machine, older), tmp_path, connect=False) is False


def test_a_stale_workdeck_plugin_asks_for_a_reinstall_with_no_install_change() -> None:
    state = _state(render={"commit": "new"}, running=["new"], setup={"workdeck_stale": True})
    planned = {a["action"]: a for a in up.actions({}, config=DEFAULTS, state=state, to="new")}
    assert planned["reinstall"]["pending"] is True and planned["reinstall"]["manual"] is False
    assert "旧的 manifest" in planned["reinstall"]["workdeck"]
    fresh = _state(render={"commit": "new"}, running=["new"], setup={"workdeck_stale": False})
    assert "reinstall" not in {
        a["action"] for a in up.actions({}, config=DEFAULTS, state=fresh, to="new")
    }


def test_the_saved_answer_and_the_workdeck_command_decide_whether_to_connect(
    tmp_path: Path,
) -> None:
    """The same conditions as the install's workdeck step (review r8 F3)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("workdeck", "workdeck.cmd"):
        command = bin_dir / name
        command.write_text("@echo off\n", encoding="utf-8")
        command.chmod(0o755)
    env = {"TSW_STATE_DIR": str(tmp_path / "state"), "PATH": str(bin_dir), "PATHEXT": ".CMD"}
    assert up.workdeck_wanted(env) is False  # no saved answers
    answers = tmp_path / "state" / "setup-answers.json"
    answers.parent.mkdir()
    for saved, wanted in (({"workdeck": True}, True), ({"workdeck": False}, False), ({}, False)):
        answers.write_text(json.dumps(saved), encoding="utf-8")
        assert up.workdeck_wanted(env) is wanted, saved
    answers.write_text(json.dumps({"workdeck": True}), encoding="utf-8")
    assert up.workdeck_wanted({**env, "PATH": str(tmp_path / "none")}) is False
    answers.write_text("not json", encoding="utf-8")
    assert up.workdeck_wanted(env) is False


@pytest.mark.use_case("UC-HOST-013")
def test_a_task_registered_before_the_repeating_trigger_asks_for_the_restart() -> None:
    # The restart registers it again (CC033, T398), even when the service runs the target.
    state = _state(
        dashboard={"installed": True, "commit": "new", "task_current": False},
        render={"commit": "new"},
        running=["new"],
    )
    planned = up.actions({}, config=DEFAULTS, state=state, to="new")
    assert [(a["action"], a["pending"]) for a in planned] == [("dashboard_restart", True)]
    current = _state(
        dashboard={"installed": True, "commit": "new", "task_current": True},
        render={"commit": "new"},
        running=["new"],
    )
    assert up.actions({}, config=DEFAULTS, state=current, to="new") == []


PYPROJECT_OLD = """[build-system]
requires = ["setuptools>=69"]

[project]
name = "task-steward"
dependencies = []

[project.scripts]
tsw = "tsw.cli:main"

[tool.setuptools.package-data]
tsw = ["host/*.md"]

[tool.ruff]
line-length = 100
"""


@pytest.mark.parametrize(
    ("after", "package"),
    [
        # Development tools' settings, comments and blank lines: nothing pip records.
        (PYPROJECT_OLD.replace("line-length = 100", "line-length = 120"), False),
        (PYPROJECT_OLD.replace("[project]", "# the package\n\n[project]"), False),
        (PYPROJECT_OLD + '\n[tool.pyright]\ninclude = ["tsw"]\n', False),
        # Comments at the end of a line, also on a table header (PR #139 review).
        (PYPROJECT_OLD.replace("dependencies = []", "dependencies = []  # none"), False),
        (PYPROJECT_OLD.replace("[project.scripts]", "[project.scripts]  # commands"), False),
        # A ``#`` inside a value is the value, not a comment.
        (PYPROJECT_OLD.replace('"task-steward"', '"task-steward#2"'), True),
        # The command entry, the dependencies, the build and the package data: pip install again.
        (PYPROJECT_OLD.replace("tsw.cli:main", "tsw.cli:run"), True),
        (PYPROJECT_OLD.replace("dependencies = []", 'dependencies = ["x"]'), True),
        (PYPROJECT_OLD.replace("setuptools>=69", "setuptools>=70"), True),
        (PYPROJECT_OLD.replace('"host/*.md"', '"host/*.md", "host/*.js"'), True),
        (PYPROJECT_OLD + '\n[project.gui-scripts]\ntsww = "tsw.cli:main"\n', True),
        (None, True),  # removed
    ],
)
def test_only_package_metadata_in_pyproject_is_a_package_change(
    after: str | None, package: bool
) -> None:
    """T416: a developer's editable install reinstalls only for what pip records."""
    found = up.categorize(
        ["pyproject.toml"],
        lambda side, path: PYPROJECT_OLD if side == "from" else after,
    )
    assert found["install"] == ["pyproject.toml"]  # the install script's machine: as before
    assert ("package" in found) is package
    assert list(found) == [c for c in up.CATEGORIES if c in found]


def _reinstall(categories: dict[str, list[str]], setup: dict[str, Any]) -> dict[str, Any] | None:
    state = _state(render={"commit": "new"}, running=["new"], setup=setup)
    planned = up.actions(categories, config=DEFAULTS, state=state, to="new")
    return next((a for a in planned if a["action"] == "reinstall"), None)


SETUP_CODE = {"install": ["tsw/setup/steps.py"]}
PACKAGE = {"install": ["pyproject.toml"], "package": ["pyproject.toml"]}
TOOLS_ONLY = {"install": ["pyproject.toml"]}


@pytest.mark.parametrize("setup", [{}, {"status": "uninstalled", "answers": True}])
def test_an_editable_install_reinstalls_only_for_package_metadata(setup: dict[str, Any]) -> None:
    """T416: code under tsw/setup/ is in effect once pulled; only pip's metadata needs
    ``pip install -e .``, and ``tsw setup install`` is never asked of a developer's machine."""
    assert _reinstall(SETUP_CODE, setup) is None
    assert _reinstall({"install": ["setup.ps1"]}, setup) is None
    assert _reinstall(TOOLS_ONLY, setup) is None
    action = _reinstall(PACKAGE, setup)
    assert action is not None and action["who"] == "user"
    assert "python -m pip install -e ." in action["how"] and str(up.REPO_ROOT) in action["how"]
    assert "tsw setup install" not in action["how"]
    assert action["pending"] is False and action["manual"] is True


@pytest.mark.parametrize("categories", [SETUP_CODE, PACKAGE, TOOLS_ONLY])
def test_a_setup_install_still_reruns_the_install_for_any_install_change(
    categories: dict[str, list[str]],
) -> None:
    """T416: the install script's machine as before; the command runs there as written."""
    for setup in ({"installed": True, "answers": True}, {"status": "installing", "answers": True}):
        action = _reinstall(categories, setup)
        assert action is not None and action["who"] == "orchestrator"
        assert (
            "重新运行 tsw setup install（" in action["how"] and "--interactive" not in action["how"]
        )
        assert "pip install" not in action["how"]
    # No saved answers (a bare rerun is refused): the user answers in a terminal.
    action = _reinstall(categories, {"installed": True, "answers": False})
    assert action is not None and action["who"] == "user"
    assert "tsw setup install --interactive" in action["how"]


def test_a_stale_plugin_or_a_failed_reinstall_names_a_command_that_runs() -> None:
    """T416: the state-only reasons keep asking for the install, with a runnable command."""
    stale = {"workdeck_stale": True}
    action = _reinstall({}, stale)
    assert action is not None and "tsw setup install --interactive" in action["how"]
    action = _reinstall({}, {**stale, "answers": True})
    assert action is not None and action["who"] == "user"
    assert "tsw setup install（" in action["how"] and "--interactive" not in action["how"]
    # A developer's machine that also has a package change gets both steps.
    action = _reinstall(PACKAGE, {**stale, "answers": True})
    assert action is not None and "pip install -e ." in action["how"]
    assert action["pending"] is True


def test_comments_are_removed_outside_strings_only() -> None:
    text = (
        'a = "x # y"  # note\n'
        "b = 'p # q' # note\n"
        'c = "esc \\" # still" # note\n'
        'd = """\nline # kept\n"""  # note\n'
        "e = 1 # note\n"
    )
    assert up.without_comments(text) == [
        'a = "x # y"  ',
        "b = 'p # q' ",
        'c = "esc \\" # still" ',
        'd = """',
        "line # kept",
        '"""  ',
        "e = 1 ",
    ]
