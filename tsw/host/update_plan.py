"""Which steps a self-update takes, from what changed between two product commits (T283).

DN030 §1 sets the principles, CC030 §1 the Claude Code specifics. ``tsw host update-plan`` is
read-only: it compares the product repository's files between the oldest version actually running
(the commit ``host render`` recorded, the commits the main session's MCP server reports) and the
target, puts every changed file into categories, turns the categories into ordered actions, and
reports the current state (render record, plugin copies, the hosted Dashboard, the user's auto
mode rules). Run again after the update, its ``pending`` list is the verification.

The category rules are pure functions over paths and file texts, unit-tested; git, the ledger and
the host's files are read by :func:`build`.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from tsw.config import DEFAULTS, load_config
from tsw.config import get as config_get
from tsw.errors import TswError, rejected
from tsw.home import Home, read_marker
from tsw.host import dashboard_service, release_notes, workdeck, workdeck_sync
from tsw.host.version import REPO_ROOT, commit_of, git
from tsw.machine import routine as routine_mod
from tsw.plugins import registry
from tsw.plugins.api import HostIntegration
from tsw.plugins.words import w

# Categories in the order their actions run (DN030 §1).
CATEGORIES = (
    "projection",
    "install",
    "package",
    "rendered",
    "instructions",
    "plugin",
    "dashboard",
    "host_rules",
    "runtime",
    "index",
    "docs",
)
# Runtime modules the MCP server never imports: a change to them is in effect for the command line
# and the hooks as soon as it is pulled, and needs no session reload. A unit test imports the MCP
# server in a fresh interpreter and checks none of these is loaded, so the list cannot go stale.
NOT_IN_MCP = frozenset(
    {
        "tsw/__main__.py",
        "tsw/cli.py",
        "tsw/host/guard.py",
        "tsw/guard/rules.py",
        "tsw/hosts/claude_code/hooks.py",
        "tsw/hosts/copilot/hooks.py",
        "tsw/host/status_app.py",
        "tsw/host/update_plan.py",
        "tsw/host/dashboard_service.py",
        "tsw/host/self_update.py",
        "tsw/host/workdeck_sync.py",
        "tsw/host/auto_update.py",
        "tsw/host/processes.py",
        # The new-version check runs as a child process of the MCP server (DN030 §3.2).
        "tsw/host/update_check.py",
    }
)
# Files whose output ``host render`` writes into the data directory or the plugin copy.
# The core's own render source (the worker instructions' copy); each host plugin adds its own
# (``HostIntegration.render_sources``, DN049 §3.9).
RENDER_SOURCES = frozenset({"tsw/roles.py"})


def render_sources() -> frozenset[str]:
    """Files whose output ``host render`` writes: the core's and every registered host's."""
    found = set(RENDER_SOURCES)
    for host in registry.host_integrations().values():
        found |= host.render_sources()
    return frozenset(found)


# Where the CLAUDE_MD template is: moved to the Claude Code plugin by T405 (DN049 §3.1); an
# update from an earlier commit still compares the old file.
# Where Claude Code's auto mode rules are written: the plugin's module, and before T405 the host
# module (a preview of an older target reads it there, DN030 §3.3).
CLAUDE_CODE_RULES = "tsw/hosts/claude_code/integration.py"
CLAUDE_CODE = frozenset({"tsw/host/claude_code.py", CLAUDE_CODE_RULES})
# Where Copilot's AGENTS_MD template and personal hooks wiring live (CP030 §3).
COPILOT_INTEGRATION = "tsw/hosts/copilot/integration.py"
COPILOT_HOOKS_WIRING = "tsw/hosts/copilot/install.py"
# The install script and its entries (DN009 §10): a change reruns ``tsw setup install``. The
# MCP server never imports ``tsw/setup/`` (checked with NOT_IN_MCP's test), so no reload.
INSTALL_FILES = frozenset({"pyproject.toml", "setup.ps1"})
INSTALL_PREFIXES = ("tsw/setup/",)
# The package metadata a pip install records (T416): what a developer's editable install
# (``pip install -e .``) only picks up when it is installed again. Its tables in PYPROJECT;
# the rest (``[tool.ruff]``, ``[tool.pyright]``, …) configures the development tools.
PYPROJECT = "pyproject.toml"
PACKAGE_TABLES = ("build-system", "project", "tool.setuptools")
TOML_TABLE = re.compile(r"^\[\[?\s*([^\[\]]+?)\s*\]\]?$")
PROJECTION = "tsw/projection.py"
INDEX = "tsw/context/index.py"
DOC_SUFFIXES = (".md", ".html")
# Skill sources and the data-directory skill each one renders to (CC012 §1, CC030 §1.3).
SKILLS = {
    "tsw/host/orchestrate_skill.md": "tsw-orchestrate",
    "tsw/host/handle_input_skill.md": "handle-input",
    "tsw/host/task_intake_skill.md": "task-intake",
    "tsw/host/gh_account_skill.md": "gh-account",
    "tsw/host/teams_chat_skill.md": "teams-chat",
    "tsw/host/update_skill.md": "tsw-update",
    "tsw/host/demo_skill.md": "tsw-demo",
}
ACTIVE_PHASES = ("starting", "standby", "live")
# The user's one-command update in a terminal (DN031, T367).
TERMINAL_COMMAND = "tsw host update"
TASK_ID = re.compile(r"(?<![A-Za-z0-9_])T\d{3,6}(?![A-Za-z0-9_])")

Git = Callable[..., "str | None"]


# ---------------------------------------------------------------------- pure rules


def classify(path: str) -> list[str]:
    """The categories of one changed file (repository-relative, ``/`` separators).

    Version constants (``projection``, ``index``) and the ``CLAUDE.md`` template
    (``instructions``) depend on file contents and are decided by :func:`categorize`.
    """
    found: list[str] = []
    top = path.split("/", 1)[0]
    if top in ("docs", "tests", "tools", ".github") or (
        "/" not in path and path.endswith(DOC_SUFFIXES)
    ):
        return ["docs"]
    if path == release_notes.PATH:
        # Always read at a commit (DN030 §3.1): the running code never loads it.
        return ["docs"]
    if path in INSTALL_FILES or path.startswith(INSTALL_PREFIXES):
        return ["install"]
    if top == "plugin":
        return ["rendered"] if path.startswith("plugin/roles/") else ["plugin"]
    if top == "tsw":
        if path in SKILLS or path.endswith("_skill.md"):
            return ["rendered"]
        if path in render_sources():
            found.append("rendered")
        found.append("runtime")
        found.append("dashboard")
        return found
    return ["docs"]


def constant(text: str | None, name: str) -> str | None:
    """The right-hand side of a module-level ``NAME = value`` line, or None."""
    if text is None:
        return None
    match = re.search(rf"^{re.escape(name)}\s*=\s*(.+?)\s*$", text, re.MULTILINE)
    return match.group(1) if match else None


def claude_md_template(text: str | None) -> str | None:
    """The ``CLAUDE_MD`` template in the Claude Code integration module, or None."""
    if text is None:
        return None
    match = re.search(r'^CLAUDE_MD = """(.*?)"""', text, re.MULTILINE | re.DOTALL)
    return match.group(1) if match else None


def without_template(text: str | None) -> str | None:
    """The Claude Code integration module without its ``CLAUDE_MD`` template: what the MCP
    server runs."""
    if text is None:
        return None
    return re.sub(r'^CLAUDE_MD = """.*?"""', "", text, count=1, flags=re.MULTILINE | re.DOTALL)


def agents_md_template(text: str | None) -> str | None:
    """The ``AGENTS_MD`` template in the Copilot integration module, or None (CP030 §3)."""
    if text is None:
        return None
    match = re.search(r'^AGENTS_MD = """(.*?)"""', text, re.MULTILINE | re.DOTALL)
    return match.group(1) if match else None


def without_agents_template(text: str | None) -> str | None:
    """The Copilot integration module without its ``AGENTS_MD`` template."""
    if text is None:
        return None
    return re.sub(r'^AGENTS_MD = """.*?"""', "", text, count=1, flags=re.MULTILINE | re.DOTALL)


def without_comments(text: str) -> list[str]:
    """The lines of a TOML text with its comments removed: a ``#`` outside a string starts one.

    Tracks basic (``"``, with backslash escapes) and literal (``'``) strings, also their
    multi-line forms across lines, so a ``#`` inside a value is kept.
    """
    out: list[str] = []
    open_quote = ""  # the delimiter of a string still open at the end of a line
    for raw in text.splitlines():
        kept: list[str] = []
        i = 0
        while i < len(raw):
            ch = raw[i]
            if open_quote:
                if open_quote[0] == '"' and ch == "\\":
                    kept.append(raw[i : i + 2])
                    i += 2
                    continue
                if raw.startswith(open_quote, i):
                    kept.append(open_quote)
                    i += len(open_quote)
                    open_quote = ""
                    continue
            elif ch == "#":
                break
            elif ch in "\"'":
                open_quote = ch * 3 if raw.startswith(ch * 3, i) else ch
                kept.append(open_quote)
                i += len(open_quote)
                continue
            kept.append(ch)
            i += 1
        if len(open_quote) == 1:
            open_quote = ""  # a one-line string never spans lines
        out.append("".join(kept))
    return out


def package_metadata(text: str | None) -> list[str] | None:
    """The lines of ``pyproject.toml`` a pip install records: its PACKAGE_TABLES and their
    sub-tables, without comments and blank lines. None when the file is missing.

    Read line by line, not with a TOML parser (``tomllib`` is Python 3.11+): a table header is a
    line that is only ``[name]`` or ``[[name]]`` once its comment is removed.
    """
    if text is None:
        return None
    found: list[str] = []
    keep = False
    for raw in without_comments(text):
        line = raw.strip()
        if not line:
            continue
        header = TOML_TABLE.match(line)
        if header:
            name = header.group(1)
            keep = any(name == t or name.startswith(f"{t}.") for t in PACKAGE_TABLES)
        if keep:
            found.append(line)
    return found


def categorize(
    paths: Iterable[str],
    show: Callable[[str, str], str | None],
    *,
    host: HostIntegration | None = None,
) -> dict[str, list[str]]:
    """Changed files by category; ``show(side, path)`` is a file's text at ``from`` / ``to``."""
    result: dict[str, list[str]] = {}

    def add(category: str, path: str) -> None:
        result.setdefault(category, [])
        if path not in result[category]:
            result[category].append(path)

    for path in sorted(set(paths)):
        for category in classify(path):
            add(category, path)
        if path == PROJECTION and constant(show("from", path), "REDUCER_VERSION") != constant(
            show("to", path), "REDUCER_VERSION"
        ):
            add("projection", path)
        if path == PYPROJECT and package_metadata(show("from", path)) != package_metadata(
            show("to", path)
        ):
            add("package", path)
        if path == INDEX and constant(show("from", path), "SCHEMA_VERSION") != constant(
            show("to", path), "SCHEMA_VERSION"
        ):
            add("index", path)
        if (host is None or host.name == "claude-code") and path in CLAUDE_CODE:
            before, after = show("from", path), show("to", path)
            if claude_md_template(before) != claude_md_template(after):
                add("instructions", path)
                if without_template(before) == without_template(after):
                    # Only the main session's instructions changed: render and reload them
                    # (update.instructions); no running code changed (DN003 §3.6).
                    for category in ("runtime", "dashboard"):
                        result[category].remove(path)
        if host is not None and host.name == "copilot" and path == COPILOT_INTEGRATION:
            before, after = show("from", path), show("to", path)
            if agents_md_template(before) != agents_md_template(after):
                add("instructions", path)
                if without_agents_template(before) == without_agents_template(after):
                    for category in ("runtime", "dashboard"):
                        result[category].remove(path)
    result = {category: paths for category, paths in result.items() if paths}
    return {category: result[category] for category in CATEGORIES if category in result}


def rules_in(text: str | None) -> list[str] | None:
    """The auto mode rules ``tsw/host/claude_code.py`` defines, read without running it: the
    names ``AUTO_MODE_RULES`` lists, each a module-level string constant (adjacent literals and
    ``+`` of them). None when the file is missing or written some other way (DN030 §3.3)."""
    if text is None:
        return None
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    values: dict[str, ast.expr] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                values[target.id] = node.value

    def string(node: ast.expr, depth: int = 0) -> str | None:
        if depth > 10:
            return None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = string(node.left, depth + 1), string(node.right, depth + 1)
            return None if left is None or right is None else left + right
        if isinstance(node, ast.Name) and node.id in values:
            return string(values[node.id], depth + 1)
        return None

    listed = values.get("AUTO_MODE_RULES")
    if not isinstance(listed, (ast.Tuple, ast.List)):
        return None
    rules = [string(item) for item in listed.elts]
    return None if not rules or any(r is None for r in rules) else [str(r) for r in rules]


def needs_reload(categories: Mapping[str, Sequence[str]]) -> list[str]:
    """Changed files that only a session reload brings into effect: the MCP server's own code and
    the plugin package (hooks registration, launcher, MCP registration)."""
    runtime = [path for path in categories.get("runtime", []) if path not in NOT_IN_MCP]
    return [*runtime, *categories.get("plugin", [])]


def _field(value: Any, key: str) -> Any:
    """``value[key]`` when ``value`` is a JSON object, else None."""
    return cast("dict[str, Any]", value).get(key) if isinstance(value, dict) else None


def task_ids(subjects: Iterable[str]) -> list[str]:
    """Task numbers named in commit subjects, in first-seen order."""
    seen: list[str] = []
    for subject in subjects:
        for task in TASK_ID.findall(subject):
            if task not in seen:
                seen.append(task)
    return seen


def rule_name(rule: str) -> str:
    return rule.split(":", 1)[0].strip()


def missing_rules(allowed: Sequence[str], wanted: Sequence[str]) -> list[dict[str, str]]:
    """Auto mode rules not present word for word: ``missing`` or ``outdated`` (same name)."""
    present = set(allowed)
    names = {rule_name(rule) for rule in allowed}
    return [
        {"rule": rule_name(rule), "state": "outdated" if rule_name(rule) in names else "missing"}
        for rule in wanted
        if rule not in present
    ]


def workdeck_wanted(env: Mapping[str, str]) -> bool:
    """Whether ``tsw setup install`` would add the Dashboard to workdeck now: the saved answer
    ``workdeck`` is true (an older answers file without it means no) and the machine has the
    ``workdeck`` command, as the install's own step checks (``tsw/setup/steps.py``)."""
    from tsw.setup.record import answers_path  # noqa: PLC0415  (command line only)

    try:
        saved: Any = json.loads(answers_path(env).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(saved, dict) or cast("dict[str, Any]", saved).get("workdeck") is not True:
        return False
    return shutil.which("workdeck", path=env.get("PATH")) is not None


def workdeck_stale(record: Any, home_root: Path, *, connect: bool) -> bool:
    """Whether the Dashboard plugin ``tsw setup`` added to workdeck is an older manifest than this
    code makes (T368 review r7 F2).

    workdeck keeps a copy of the manifest it was given, so a new field (``files``) reaches it only
    when ``tsw setup install`` re-adds the plugin, which it does when the manifest's digest
    differs from the one it recorded. Comparing that digest with the manifest made now from the
    recorded interpreter, checkout and data directory finds the difference whichever commit
    introduced it, also on an installation that updated before this check existed.

    ``connect`` is whether the install would add the plugin now (the saved answer and a
    ``workdeck`` command, as its step decides): a user who chose not to connect any more, or a
    machine without workdeck, is not asked for a reinstall that would skip the step and leave the
    old digest, nor is the plugin turned back on (T368 review r8 F3).
    """
    if not connect:
        return False
    entry = record.step("workdeck")
    python, checkout = record.get("python"), record.get("checkout")
    if not entry.get("added") or not isinstance(python, str) or not isinstance(checkout, str):
        return False
    home = record.get("home")
    root = Path(home) if isinstance(home, str) and home else home_root
    value = workdeck.manifest(root, python=python, checkout=Path(checkout))
    return entry.get("digest") != workdeck.digest(value)


def _hooks_wiring_changed(
    categories: Mapping[str, Sequence[str]],
    state: Mapping[str, Any],
    *,
    enabled: bool,
) -> bool:
    """Whether Copilot's personal hooks file (``~/.copilot/hooks/task-steward.json``) changed
    or differs from the rendered reference copy (CP030 §1, §3)."""
    if not enabled:
        return False
    if any(COPILOT_HOOKS_WIRING in paths for paths in categories.values()):
        return True
    plugin = cast("Mapping[str, Any]", state.get("plugin") or {})
    copies = cast("Sequence[Any]", plugin.get("copies") or ())
    return any(
        isinstance(copy, Mapping)
        and "hooks" in cast("Sequence[Any]", cast("Mapping[str, Any]", copy).get("differs") or ())
        for copy in copies
    )


def actions(
    categories: Mapping[str, Sequence[str]],
    *,
    config: Mapping[str, Any],
    state: Mapping[str, Any],
    to: str,
    host: HostIntegration | None = None,
    skills_dir: str = ".claude/skills",
) -> list[dict[str, Any]]:
    """The ordered actions for these categories and this state (DN030 §1, CC030 §1.2).

    Each action says its impact (``none``, ``session``, ``user``, ``blocking``), who runs it and
    how, and whether it is still ``pending`` given the state. Actions no state can show as done
    (re-reading skills, compacting or clearing the main session) are ``manual``: never pending,
    the main session confirms them itself.
    """
    out: list[dict[str, Any]] = []
    reload_files = needs_reload(categories)
    reload_mode = str(config_get(dict(config), "update.reload") or "restart_host")
    instructions_mode = str(config_get(dict(config), "update.instructions") or "compact")
    rendered = cast("Mapping[str, Any]", state.get("render") or {})
    render_current = rendered.get("commit") == to
    projection = state.get("projection")
    if "projection" in categories or projection == "rebuild_required":
        out.append(
            {
                "action": "ledger_rebuild",
                "impact": "blocking",
                "who": "user",
                "how": "投影版本变了：新的命令行与 hooks 拒绝旧投影，旧的 MCP 拒绝重建后的投影，"
                f"重建之后必须重启 {w('app')}。请用户在会话外的终端运行 "
                f"{TERMINAL_COMMAND}（它确认重启后重建投影并做完终端能做的其余步骤），"
                "重启 app 后由新的 MCP 验证（DN031）",
                # Done once this (new) code reads the projection; unknown counts as not done.
                # In a preview (DN030 §3.3) the code that reads it is still the old one: a new
                # projection version is always still to do.
                "pending": projection != "readable"
                or (bool(state.get("preview")) and "projection" in categories),
            }
        )
    setup = cast("Mapping[str, Any]", state.get("setup") or {})
    # An install that stopped halfway (``installing``) is still the install script's machine:
    # rerunning it finishes the install (T367 r2 F7).
    installed_by_setup = bool(setup.get("installed")) or setup.get("status") == "installing"
    last = cast("Mapping[str, Any]", state.get("last_update") or {})
    # A reinstall that the last terminal update could not do (T367 r1 F4): the render record has
    # moved on, so the commits no longer show it; it stays pending until an install completes.
    retry_install = "reinstall" in cast("list[Any]", last.get("failed") or []) and str(
        setup.get("completed_at") or ""
    ) < str(last.get("at") or "")
    # The Dashboard plugin the install script added to workdeck is an older manifest: the
    # portal does not get what it declares now (``files``, T368) until the install re-adds it.
    # A workdeck that reports its entries has them brought up to date by ``dashboard_restart``
    # instead (DN032 T3); only an older one still needs the install to re-add it.
    deck_state = cast("Mapping[str, Any]", state.get("workdeck") or {})
    stale_plugin = bool(setup.get("workdeck_stale")) and not deck_state.get("supported")
    # The command a rerun of the install takes on this machine: the saved answers, or the
    # questions asked again in a terminal when there are none (T416).
    answers = bool(setup.get("answers"))
    setup_command = "tsw setup install" if answers else "tsw setup install --interactive"
    # Package metadata a developer's editable install only picks up when pip installs it again;
    # its code (``tsw/setup/`` too) is in effect as soon as it is pulled (T416).
    pip_step = (
        f"包元数据变了（{PYPROJECT} 的命令入口、依赖等）：请用户在产品仓库 {REPO_ROOT} 中重新运行 "
        "python -m pip install -e ."
    )
    package = not installed_by_setup and "package" in categories
    if (installed_by_setup and "install" in categories) or retry_install or stale_plugin:
        by_main = installed_by_setup and answers
        out.append(
            {
                "action": "reinstall",
                "impact": "user",
                "who": "orchestrator" if by_main else "user",
                "how": (
                    "重新运行 tsw setup install（安装"
                    "脚本改变了：垫片、PATH、插件来源、用户设置等只做"
                    "缺少或不一致的部分；主会话中可以直接运行，单独一条命令，DN009 §8、§10）"
                    if by_main
                    else f"请用户在终端运行 {setup_command}（"
                    + ("没有保存的安装答案，逐项回答后安装并保存答案，" if not answers else "")
                    + "只做缺少或不一致的部分，DN009 §10）"
                    + (f"；{pip_step}" if package else "")
                ),
                # A failed reinstall and a stale workdeck plugin show in the state; anything
                # else the main session confirms with the user.
                "pending": retry_install or stale_plugin,
                "manual": not (retry_install or stale_plugin),
                **({"retry": "上次终端更新中重跑安装失败"} if retry_install else {}),
                **(
                    {"workdeck": "workdeck 中的 Dashboard 插件是旧的 manifest，重跑安装时替换"}
                    if stale_plugin
                    else {}
                ),
            }
        )
    elif package:
        # Not installed by the install script: a developer's editable install (DN015 §1).
        out.append(
            {
                "action": "reinstall",
                "impact": "user",
                "who": "user",
                "how": f"{pip_step}（可编辑安装：代码改动拉取后即生效，只有包元数据要重新安装）",
                "pending": False,
                "manual": True,
            }
        )
    if {"rendered", "instructions", "plugin"} & set(categories) or not render_current:
        out.append(
            {
                "action": "render",
                "impact": "none",
                "who": "orchestrator",
                "how": "在数据目录运行 tsw host render（生成说明、skill、worker 说明与设置，"
                "更新插件副本）",
                "pending": not render_current,
            }
        )
    plugin = cast("Mapping[str, Any]", state.get("plugin") or {})
    if plugin.get("installed") and not plugin.get("current"):
        out.append(
            {
                "action": "plugin_copy",
                "impact": "none",
                "who": "orchestrator",
                "how": "插件副本与 plugin/ 不一致：运行 tsw host render；仍不一致时按其输出的 next "
                "先卸载再安装",
                "pending": True,
            }
        )
    skills = [SKILLS[path] for path in categories.get("rendered", []) if path in SKILLS]
    if skills:
        skill_how = (
            "render 后用 Read 重读本会话已调用过的这些 skill（.claude/skills/<名>/"
            "SKILL.md）；没调用过的不用读"
            if skills_dir == ".claude/skills"
            else f"render 后重读本会话已调用过的这些 skill（{skills_dir}/<名>/SKILL.md）；"
            "没调用过的不用读"
        )
        out.append(
            {
                "action": "reread_skills",
                "impact": "none",
                "who": "orchestrator",
                "how": skill_how,
                "skills": skills,
                "pending": False,
                "manual": True,
            }
        )
    dashboard = cast("Mapping[str, Any]", state.get("dashboard") or {})
    # The Dashboard workdeck starts and its entry there (DN032, T382): an older workdeck
    # cannot say which commit runs, so its entries count when the Dashboard's code changed.
    deck = cast("Mapping[str, Any]", state.get("workdeck") or {})
    late = [
        item
        for item in workdeck_sync.behind(deck, to)
        # a failed query is never filtered: the state cannot be checked (self-review r2 F5)
        if item["why"] != "unknown" or "dashboard" in categories
    ]
    # A task registered before T398 is registered again by the restart (CC033).
    stale_task = dashboard.get("task_current") is False
    hosted = bool(dashboard.get("installed")) and (
        "dashboard" in categories or dashboard.get("commit") != to or stale_task
    )
    if hosted or late:
        step = workdeck_sync.user_step(deck, late)
        out.append(
            {
                "action": "dashboard_restart",
                "impact": "none",
                "who": "user" if step else "orchestrator",
                "how": (
                    step
                    if step
                    else "运行 tsw dashboard restart（不读取令牌；也让 workdeck 启动的 Dashboard "
                    "与插件条目跟上）"
                ),
                "pending": (
                    bool(dashboard.get("installed"))
                    and (dashboard.get("commit") != to or stale_task)
                )
                or bool(late),
                **({"workdeck": late} if late else {}),
            }
        )
    rules = cast("list[Any]", state.get("host_rules") or [])
    if state.get("host_rules_readable") is False:
        out.append(
            {
                "action": "host_rules",
                "impact": "user",
                "who": "user",
                "how": "用户设置 settings.json 不是合法的 JSON，无法核对 auto 模式规则："
                f"请用户修正它，再在终端运行 {TERMINAL_COMMAND}",
                "readable": False,
                "rules": [],
                "pending": True,
            }
        )
    elif rules:
        out.append(
            {
                "action": "host_rules",
                "impact": "user",
                "how": (
                    "重新运行 tsw setup install：用户同意由安装脚本维护用户设置，它按规则名替换"
                    "旧文本（先备份，DN009 §7）"
                    if setup.get("user_settings")
                    else f"请用户在会话外的终端运行 {TERMINAL_COMMAND}：它确认后先备份用户设置，"
                    "只按规则名替换 TaskSteward 的 auto 模式规则（DN031）"
                ),
                "who": "orchestrator" if setup.get("user_settings") else "user",
                "rules": rules,
                "pending": True,
            }
        )
    running = [str(c) for c in cast("list[Any]", state.get("running") or [])]
    mcp_reload_host = bool(host and host.capabilities().mcp_reload)
    hooks_changed = _hooks_wiring_changed(
        categories, state, enabled=mcp_reload_host or reload_mode == "reload_mcp"
    )
    hooks_notice_text = (
        "hooks 配置（~/.copilot/hooks/task-steward.json）已更新：新建会话自动生效；"
        "/mcp reload 不重载已有会话的 hooks，已有运行中会话若需立即使用新 hooks "
        f"请重启会话或 {w('app')}，否则可不打断（CP030 §1）"
    )
    if reload_files:
        if reload_mode == "reload_mcp":
            how = (
                "请用户在主会话输入框输入 /mcp reload 原地重载 tsw MCP server"
                "（不中断运行中的 worker 与例行会话，也不丢失主会话上下文）；"
                "重载后发一句话验证（CP030 §2）"
            )
            if hooks_changed:
                how = f"{how}；{hooks_notice_text}"
            entry: dict[str, Any] = {
                "action": "reload",
                "mode": "reload_mcp",
                "impact": "session",
                "who": "user",
                "how": how,
                "files": reload_files,
                "pending": not running or any(c != to for c in running),
            }
            if hooks_changed:
                entry["hooks_changed"] = True
            out.append(entry)
        else:
            out.append(
                {
                    "action": "reload",
                    "mode": reload_mode,
                    "impact": "session",
                    "who": "user" if reload_mode == "restart_host" else "orchestrator",
                    "how": (
                        f"请用户重启 {w('app')}（会打断各会话正在进行的一轮；先报告执行中的会话）"
                        if reload_mode == "restart_host"
                        else "创建接班主会话并让出调度租约（CC030 §1.4）"
                    ),
                    "files": reload_files,
                    "pending": not running or any(c != to for c in running),
                }
            )
    if "instructions" in categories and (not reload_files or reload_mode == "reload_mcp"):
        mode = reload_mode if instructions_mode == "reload" else instructions_mode
        if mode == "reload_mcp":
            # /mcp reload only restarts MCP servers and does not re-read AGENTS.md (CP030 §2.2).
            mode = "compact"
        how = {
            "compact": "更新的最后一步，请用户在主会话输入 /compact",
            "clear": "记账后调用 clear_session(self)，本轮结束后清空",
            "restart_host": f"请用户重启 {w('app')}",
            "new_session": "创建接班主会话并让出调度租约（CC030 §1.4）",
        }[mode]
        out.append(
            {
                "action": "instructions",
                "mode": mode,
                "impact": "session",
                "who": "user" if mode in ("compact", "restart_host") else "orchestrator",
                "how": how,
                "pending": mode in ("restart_host", "new_session") and running != [to],
                "manual": mode in ("compact", "clear"),
            }
        )
    if hooks_changed and not reload_files:
        out.append(
            {
                "action": "hooks_notice",
                "impact": "none",
                "who": "user",
                "how": hooks_notice_text,
                "pending": False,
                "manual": True,
            }
        )
    return out


def needs_app_restart(planned: Sequence[Mapping[str, Any]]) -> list[str]:
    """The pending actions that end with restarting the host app: a ledger rebuild (the old MCP
    refuses the rebuilt projection) and a reload or instructions reload by restarting the app."""
    return [
        str(a["action"])
        for a in planned
        if a.get("pending") and (a["action"] == "ledger_rebuild" or a.get("mode") == "restart_host")
    ]


def terminal_advice(planned: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Whether the main session sends the user to ``tsw host update`` (DN031, M-T367-1):
    when the update ends with restarting the app, or the user's auto mode rules must change and
    the install script does not maintain the user settings. Otherwise the main session does it."""
    reasons = needs_app_restart(planned)
    reasons += [
        str(a["action"])
        for a in planned
        if a["action"] == "host_rules" and a.get("pending") and a.get("who") == "user"
    ]
    return {"recommended": bool(reasons), "reasons": reasons, "command": TERMINAL_COMMAND}


# ---------------------------------------------------------------------- git and state


def _oldest(repo: Path, commits: Sequence[str]) -> str | None:
    if len(commits) == 1:
        return commits[0]
    out = git(repo, "merge-base", "--octopus", *commits)
    return out.strip() if out else None


def _active_sessions(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT task_id, attempt, phase, session_ref, session_name FROM attempts "
        "WHERE phase IN (?, ?, ?) ORDER BY task_id, attempt",
        ACTIVE_PHASES,
    ).fetchall()
    newest = routine_mod.latest(conn)
    return {
        "workers": [dict(row) for row in rows],
        "routine": None
        if newest is None
        else {k: newest.get(k) for k in ("generation", "status", "session_id")},
    }


def user_auto_rules(
    env: Mapping[str, str], host: HostIntegration | None = None
) -> list[str] | None:
    """The standing rules in the user's host settings (Claude Code: ``autoMode.allow``), or None
    when unreadable. No file means no rules: every rule is missing (T367 r1 F5)."""
    return (host or registry.host()).setup_steps().user_auto_rules(env)


def build(
    home: Home,
    *,
    env: Mapping[str, str],
    config: Mapping[str, Any],
    conn: sqlite3.Connection | None,
    to: str | None = None,
    start: str | None = None,
    running: Sequence[str] = (),
    repo: Path = REPO_ROOT,
    dashboard: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The update plan between the running version and ``to`` (``HEAD`` by default).

    ``running`` are what the sessions loaded: the MCP server's commit and the plugin copy's
    version (``whoami``'s ``runtime``); one that is not a commit of the product repository (a
    plugin loaded in place, say) is listed as ``unresolved``. Without ``conn`` (the projection
    needs a rebuild first) the sessions are not listed and ``ledger_rebuild`` comes first.
    """
    target = commit_of(repo, to or "HEAD")
    if target is None:
        raise rejected("找不到终点提交", reason="invalid_input", field="to", value=to or "HEAD")
    marker = read_marker(home.root)
    rendered: Any = marker.get("rendered")
    render_commit = _field(rendered, "commit")
    host = registry.configured_host(load_config(home))
    copies = host.installed_copies(env)
    sources: list[dict[str, str]] = []
    unresolved: list[str] = []
    if start:
        resolved = commit_of(repo, start)
        if resolved is None:
            raise rejected("找不到起点提交", reason="invalid_input", field="from", value=start)
        base, sources = resolved, [{"source": "from", "commit": resolved}]
    else:
        for commit in running:
            resolved = commit_of(repo, commit) if commit.strip() else None
            if resolved is None:
                unresolved.append(commit)
                continue
            sources.append({"source": "running", "commit": resolved})
        if isinstance(render_commit, str) and commit_of(repo, render_commit):
            sources.append({"source": "rendered", "commit": str(commit_of(repo, render_commit))})
        if not sources:
            for copy in copies:
                version = copy.get("version")
                resolved = commit_of(repo, str(version)) if version else None
                if resolved:
                    sources.append({"source": "plugin_version", "commit": resolved})
        if not sources:
            raise rejected(
                "不知道运行中的版本：没有 render 记录、--running 或可识别的插件副本版本；"
                "请用 --from 给出起点",
                reason="from_unknown",
            )
        base = _oldest(repo, [s["commit"] for s in sources]) or sources[0]["commit"]
    names = git(repo, "diff", "--name-only", f"{base}..{target}") or ""
    changed = [line.strip() for line in names.splitlines() if line.strip()]

    def show(side: str, path: str) -> str | None:
        return git(repo, "show", f"{base if side == 'from' else target}:{path}")

    categories = categorize(changed, show, host=host)
    subjects = (git(repo, "log", "--format=%s", f"{base}..{target}") or "").splitlines()
    tasks = [
        {
            "task_id": task,
            "reports": sorted(
                p.relative_to(home.root).as_posix()
                for p in (home.root / "runs" / task).glob("*/result.md")
            ),
        }
        for task in task_ids(subjects)
    ]
    allowed = user_auto_rules(env, host)
    from tsw.setup.record import InstallRecord, answers_path  # noqa: PLC0415  (command line only)

    record = InstallRecord.load(env)
    setup_state = {
        "installed": record.get("status") == "installed",
        "status": record.get("status"),
        # Saved answers: a rerun of the install needs no questions (T416).
        "answers": answers_path(env).is_file(),
        "user_settings": bool(record.step("user_settings")),
        "completed_at": record.get("completed_at"),
        "workdeck_stale": workdeck_stale(record, home.root, connect=workdeck_wanted(env)),
    }
    # A preview (the target is not the checkout's HEAD, DN030 §3.3) judges by the target: its
    # rule texts, read from the target's source; the running code's when they cannot be read.
    # Only Claude Code's rules are written where the target's source can be read (CLAUDE_CODE).
    preview = target != commit_of(repo, "HEAD")
    wanted: Sequence[str] = host.auto_mode_rules()
    rules_source = "running"
    if preview and host.name == "claude-code":
        for path in (CLAUDE_CODE_RULES, *sorted(CLAUDE_CODE - {CLAUDE_CODE_RULES})):
            found = rules_in(git(repo, "show", f"{target}:{path}"))
            if found is not None:
                wanted, rules_source = found, "target"
                break
    rules = [] if allowed is None else missing_rules(allowed, wanted)
    state: dict[str, Any] = {
        "render": rendered if isinstance(rendered, dict) else None,
        "plugin": {
            "installed": bool(copies),
            "current": bool(copies) and all(c.get("current") for c in copies),
            "copies": copies,
        },
        "dashboard": dict(dashboard) if dashboard is not None else None,
        "workdeck": workdeck_sync.state(home, env),
        "host_rules": rules,
        "host_rules_readable": allowed is not None,
        "host_rules_source": rules_source,
        "preview": preview,
        "running": [s["commit"] for s in sources if s["source"] == "running"],
        "projection": "readable" if conn is not None else "rebuild_required",
        "setup": setup_state,
        # The last update ``tsw host update`` made in a terminal (DN031): the main
        # session continues from it.
        "last_update": marker.get("updated") if isinstance(marker.get("updated"), dict) else None,
    }
    skills_rel = host.skills_dir(home).relative_to(home.root).as_posix()
    planned = actions(
        categories, config=config, state=state, to=target, host=host, skills_dir=skills_rel
    )
    return {
        "from": base,
        "to": target,
        "from_sources": sources,
        "unresolved": unresolved,
        "commits": len(subjects),
        "changed": changed,
        "categories": categories,
        "actions": planned,
        "pending": [a["action"] for a in planned if a.get("pending")],
        "manual": [a["action"] for a in planned if a.get("manual")],
        "terminal": terminal_advice(planned),
        "tasks": tasks,
        # What the update brings the user (DN030 §3.1), oldest first.
        "release_notes": release_notes.between(base, target, repo),
        "sessions": _active_sessions(conn) if conn is not None else {"unavailable": True},
        "state": state,
    }


def current(
    home: Home,
    ledger: Any,
    *,
    env: Mapping[str, str],
    to: str | None = None,
    start: str | None = None,
    running: Sequence[str] = (),
    repo: Path = REPO_ROOT,
) -> dict[str, Any]:
    """:func:`build` with this data directory's configuration, ledger and Dashboard service: what
    ``tsw host update-plan`` prints and ``tsw host update`` acts on. ``ledger`` is a
    :class:`tsw.ledger.Ledger`; an invalid configuration plans with the defaults and reports its
    problems; a projection that needs a rebuild plans without the ledger (``ledger_rebuild``)."""
    config = load_config(home)
    port = int(config.get("dashboard.port")) if config.valid else int(DEFAULTS["dashboard"]["port"])
    plan: dict[str, Any] = {
        "env": env,
        "config": config.values if config.valid else DEFAULTS,
        "to": to,
        "start": start,
        "running": list(running),
        "repo": repo,
        "dashboard": dashboard_service.status(home, env, port),
    }
    problems = {} if config.valid else {"config_problems": config.problems}
    try:
        with ledger.view() as conn:
            return {**build(home, conn=conn, **plan), **problems}
    except TswError as exc:
        # After pulling a new projection version the ledger cannot be read until it is rebuilt;
        # the plan says so first (DN030 §1, ``projection``).
        if exc.details.get("reason") != "rebuild_required":
            raise
    return {**build(home, conn=None, **plan), **problems}
