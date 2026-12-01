"""The ``codex`` host integration (DN006 §6.3, CX006 §3, §4): generated files for a data
directory whose main host is Codex.

``tsw host render`` with ``plugins.host_integration: codex`` writes, from the same sources as the
Claude Code integration expanded for Codex (:mod:`tsw.host.host_blocks`):

- ``AGENTS.md`` (the ``CLAUDE.md`` template's Codex part) and the project skills under
  ``.agents/skills/<name>/SKILL.md``: ``orchestrate``, ``handle-input``, ``task-intake``,
  ``gh-account``, ``tsw-update`` and ``tsw-demo``. The Teams channel's skill is not rendered: it
  works through the routine session, which a Codex data directory does not run yet (CX006 §1);
- ``roles/worker.md``, the worker instructions for Codex (:mod:`tsw.roles`);
- a local Codex marketplace ``codex/marketplace`` with the plugin ``task-steward``: its MCP
  server and hooks. Codex expands no variable in a plugin's MCP entry and resolves no path
  against the plugin's folder (CX006 §3.1, measured M1), so the entry is written with absolute
  paths: the Python running this render and the checkout's ``plugin/bin/tsw_launch.py``. Codex
  runs hook commands through PowerShell on Windows, where a quoted path followed by arguments is
  a syntax error (M2): the hook commands are unquoted, and a path with a space is refused.

Installing the marketplace into Codex and trusting the hooks are ``tsw setup``'s steps (CX006
§8, S3); :func:`update_plugin` only brings an installed plugin up to date.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from tsw import __version__
from tsw.errors import rejected
from tsw.home import Home
from tsw.host import claude_code as cc
from tsw.host.identity import HOST_ENV
from tsw.roles import render_roles
from tsw.storage.fs import atomic_write

HOST = "codex"
REPO_ROOT = cc.PLUGIN_DIR.parent
LAUNCHER = Path("plugin") / "bin" / "tsw_launch.py"
AGENTS_MD = Path("AGENTS.md")
SKILLS_DIR = Path(".agents") / "skills"
# The project skills a Codex data directory gets: source → skill name.
SKILLS = {
    cc.ORCHESTRATE_SKILL: "orchestrate",
    cc.HANDLE_INPUT_SKILL: "handle-input",
    cc.TASK_INTAKE_SKILL: "task-intake",
    cc.GH_ACCOUNT_SKILL: "gh-account",
    cc.UPDATE_SKILL: "tsw-update",
    cc.DEMO_SKILL: "tsw-demo",
}
MARKETPLACE = "task-steward-local"
PLUGIN = "task-steward"
PLUGIN_ID = f"{PLUGIN}@{MARKETPLACE}"
MARKETPLACE_DIR = Path("codex") / "marketplace"
MARKETPLACE_FILE = MARKETPLACE_DIR / ".agents" / "plugins" / "marketplace.json"
PLUGIN_ROOT = MARKETPLACE_DIR / "plugins" / PLUGIN
PLUGIN_MANIFEST = PLUGIN_ROOT / ".codex-plugin" / "plugin.json"
PLUGIN_MCP = PLUGIN_ROOT / ".mcp.json"
PLUGIN_HOOKS = PLUGIN_ROOT / "hooks" / "hooks.json"
# The five hook events, as for Claude Code (CX006 §4.1); PreToolUse sees Codex's shell tool
# (``Bash``) and its edit tool (``apply_patch``).
HOOK_EVENTS: dict[str, str | None] = {
    "SessionStart": None,
    "PreToolUse": "Bash|apply_patch",
    "PostToolUse": "mcp__workiq__fetch",
    "UserPromptSubmit": None,
    "Stop": None,
}
UPDATE_TIMEOUT_SECONDS = 300
CAPABILITIES = {
    "name": HOST,
    # Enforced once the user trusted the plugin's hooks (CX006 §4.3); a session whose hooks
    # never ran (``whoami.hooks: unseen``) is advisory.
    "enforcement": "enforced",
    "covers": ["write_scope", "push", "pr", "ledger", "session_start"],
}
RESTART = (
    "Codex 会话重新开始（新线程，或重启 Codex app）后才用上新的 AGENTS.md、skill、插件与 tsw "
    "运行时；插件的 hooks 命令变化时 Codex 会要求重新信任"
)


def _no_space(label: str, path: Path) -> str:
    text = str(path)
    if " " in text:
        raise rejected(
            f"{label}的路径含空格：Codex 在 Windows 上经 PowerShell 运行 hook 命令，路径不能加"
            f"引号（CX006 §3.1），所以不能用这个路径：{text}。把 Python 或产品检出放到不含空格的"
            "路径后再运行 tsw host render",
            reason="path_has_space",
            path=text,
        )
    return text


def plugin_files(
    *, python: str | Path | None = None, checkout: Path | None = None
) -> dict[Path, bytes]:
    """The generated plugin and marketplace, by path relative to the data directory."""
    interpreter = _no_space("运行 tsw 的 Python ", Path(python or sys.executable))
    repo = checkout or REPO_ROOT
    launcher = _no_space("产品检出中的 tsw_launch.py ", repo / LAUNCHER)
    marketplace = {
        "name": MARKETPLACE,
        "interface": {"displayName": "TaskSteward (local)"},
        "plugins": [
            {
                "name": PLUGIN,
                "source": {"source": "local", "path": f"./plugins/{PLUGIN}"},
                "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                "category": "Productivity",
            }
        ],
    }
    manifest = {
        "name": PLUGIN,
        "version": __version__,
        "description": "TaskSteward：tsw MCP server 与 hooks（由 tsw host render 生成）",
        "mcpServers": "./.mcp.json",
        "hooks": "./hooks/hooks.json",
    }
    # No ``--home``: the server runs in the thread's folder and tsw finds the data directory
    # that claims it; a thread elsewhere is an unknown session there (CX006 §3.1).
    mcp = {
        "mcpServers": {
            "tsw": {
                "command": interpreter,
                "args": ["-X", "utf8", "-u", launcher, "mcp"],
                "env": {HOST_ENV: HOST, "TSW_REPO": str(repo)},
                # tsw checks every call's role itself (DN001 §7.1).
                "default_tools_approval_mode": "approve",
            }
        }
    }
    hooks: dict[str, list[dict[str, Any]]] = {}
    for event, matcher in HOOK_EVENTS.items():
        entry: dict[str, Any] = {}
        if matcher:
            entry["matcher"] = matcher
        command = f"{interpreter} -X utf8 {launcher} guard {event} --host {HOST}"
        entry["hooks"] = [{"type": "command", "command": command}]
        hooks[event] = [entry]

    def as_json(value: Any) -> bytes:
        return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    return {
        MARKETPLACE_FILE: as_json(marketplace),
        PLUGIN_MANIFEST: as_json(manifest),
        PLUGIN_MCP: as_json(mcp),
        PLUGIN_HOOKS: as_json({"hooks": hooks}),
    }


def render_instructions(
    home: Home, *, python: str | Path | None = None, checkout: Path | None = None
) -> list[Path]:
    """Write ``AGENTS.md``, the project skills, the worker instructions and the generated
    plugin into the data directory; returns what was written. Nothing is written when a path
    the hooks need has a space."""
    plugin = plugin_files(python=python, checkout=checkout)  # refuses before any write
    written: list[Path] = []
    agents = home.root / AGENTS_MD
    atomic_write(agents, cc.claude_md_text(home, HOST).encode("utf-8"))
    written.append(agents)
    for source, name in SKILLS.items():
        target = home.root / SKILLS_DIR / name / "SKILL.md"
        atomic_write(target, cc.skill_bytes(source, HOST))
        written.append(target)
    for relative, data in plugin.items():
        target = home.root / relative
        atomic_write(target, data)
        written.append(target)
    written.extend(render_roles(home.root, HOST))
    return written


def codex_home(env: Mapping[str, str]) -> Path:
    """Codex's own folder: ``CODEX_HOME``, else ``~/.codex``."""
    explicit = env.get("CODEX_HOME")
    return Path(explicit).expanduser() if explicit else Path.home() / ".codex"


def installed(env: Mapping[str, str]) -> bool:
    """Whether Codex keeps a copy of the plugin from the local marketplace (M1: installing
    copies it into the plugin cache)."""
    return (codex_home(env) / "plugins" / "cache" / MARKETPLACE / PLUGIN).is_dir()


def update_plugin(home: Home, env: Mapping[str, str]) -> dict[str, Any]:
    """Bring an installed Codex plugin up to date with the files just rendered (CX006 §3.1).

    Nothing runs when Codex has no copy of the plugin (installing it is ``tsw setup``'s step,
    CX006 §8) or the ``codex`` command is not found; the report says what to do.
    """
    source = home.root / MARKETPLACE_DIR
    command = f"codex plugin add {PLUGIN_ID}"
    report: dict[str, Any] = {"host": HOST, "source": str(source), "command": command}
    if not installed(env):
        report["note"] = (
            f"Codex 中没有安装 {PLUGIN_ID}：安装（codex plugin marketplace add {source}、"
            f"{command}）与信任 hooks 由 tsw setup 完成（CX006 §8），或按此手工安装"
        )
        return report
    executable = shutil.which("codex", path=env.get("PATH", os.defpath))
    if executable is None:
        report["update"] = {"ran": False, "reason": "找不到 codex 命令", "command": command}
        return report
    from tsw.host import codex_install  # noqa: PLC0415  (it imports this module)

    listed, registered = codex_install.marketplace_root(executable, env)
    if not listed or registered is None:
        # Without the registered source nothing says `codex plugin add` would copy from this
        # data directory's marketplace: not run, not verified (T371 PR review thread 1).
        reason = (
            "读不到 Codex 的市场列表（codex plugin marketplace list），没有核对来源"
            if not listed
            else f"Codex 中没有登记 {MARKETPLACE}"
        )
        report["update"] = {"ran": False, "verified": False, "reason": reason, "command": command}
        report["note"] = "修正后重新运行 tsw host render；或在本数据目录重跑 tsw setup install"
        return report
    if codex_install.norm_root(registered) != codex_install.norm_root(str(source)):
        # `codex plugin add` copies from the registered marketplace: from another data
        # directory's, the plugin would not follow this render (T371 S3).
        report["update"] = {
            "ran": False,
            "reason": f"Codex 中的 {MARKETPLACE} 登记的来源是 {registered}，不是本数据目录",
            "command": command,
        }
        report["note"] = (
            "在本数据目录运行 tsw setup install（宿主选 codex）改登记本数据目录的市场，"
            "插件才指向本次 render 的检出"
        )
        return report
    try:
        proc = subprocess.run(
            [executable, "plugin", "add", PLUGIN_ID],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=dict(env),
            timeout=UPDATE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        report["update"] = {"ran": True, "command": command, "error": str(exc)}
        return report
    output = f"{proc.stdout}\n{proc.stderr}".strip()
    report["update"] = {
        "ran": True,
        "command": command,
        "returncode": proc.returncode,
        "output": output[-2000:],
    }
    report["next"] = RESTART
    return report
