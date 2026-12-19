"""tsw's wiring in the GitHub Copilot app, and the app's part of ``tsw setup`` (CP006 §1, §5).

The app loads personal hooks from ``<COPILOT_HOME>/hooks/*.json`` and personal MCP servers from
``<COPILOT_HOME>/mcp-config.json`` (``COPILOT_HOME`` defaults to ``~/.copilot``) for every
session, wherever it runs: a worker in the worktree the app made has only the repository's own
files, so tsw cannot rely on a repository's ``.github/hooks`` (CP006 §1). This is CP006 §1's
alternative to a plugin package: the app's plugin layout changed (the runtime's changelog: hooks
only under ``com.github.copilot/``) and a local directory install is deprecated, while the
personal hooks directory and MCP configuration are the documented places.

- ``hooks/task-steward.json`` is tsw's own file: every hook runs one PowerShell line that starts
  ``tsw_launch.py guard <event> --host copilot`` with the hook input and prints its answer; when
  Python is missing, fails or prints nothing it prints ``{}`` (allow) and exits 0, because the
  app's ``preToolUse`` stops the tool when a hook fails (CP008 §2, confirmed fail-closed on
  Desktop App 1.8.0 for ``exec``/``args`` missing executable and non-zero exit). ``preToolUse``
  and ``postToolUse`` emit the app's native ``matcher`` by default (verified on Desktop App 1.8.0:
  unmatched read/search/shell/MCP tools start no process and parallel calls dispatch individually,
  CP008 §5); set ``TSW_COPILOT_NATIVE_MATCHER=0`` to omit ``matcher`` as an emergency rollback.
  The PowerShell line also keeps the same filter as a fallback for runtimes that ignore
  ``matcher`` (and passes ``toolCalls`` batches). ``preMcpToolCall`` is no longer registered
  after Desktop App 1.8.0 verified per-session MCP process env across new, ``/mcp reload`` and
  resume (CP012 §2.1); the codec still handles it for older wirings during upgrade.
- ``mcp-config.json`` gets the server ``tsw`` (``TSW_HOST=copilot``); the user's other servers
  stay as they are, and the file is backed up before tsw changes it.

``tsw host render`` writes the same two pieces into the data directory (``copilot/plugin/``) as
the reference copy; ``tsw setup install`` (the ``user_settings`` step, after the data directory
exists) and :func:`update_wiring` (after a render) put them into ``COPILOT_HOME``. tsw writes
nothing else of the app's: no settings, no permission rules (CP008 §4).

The ``plugin`` step of ``tsw setup`` has nothing to install for this host; :func:`find_claude`
is the step's prerequisite, the app's executable.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from tsw.hosts.copilot import MCP_SERVER
from tsw.storage.fs import atomic_write
from tsw.winproc import no_window

CHECKOUT = Path(__file__).resolve().parents[3]
HOOKS_FILE = "task-steward.json"
MCP_FILE = "mcp-config.json"
# The reference copies ``tsw host render`` writes into the data directory (CP006 §1).
PLUGIN_DIR = Path("copilot") / "plugin"
REF_HOOKS = PLUGIN_DIR / "hooks.json"
REF_MCP = PLUGIN_DIR / "mcp.json"
HOOK_EVENTS = (
    "sessionStart",
    "userPromptSubmitted",
    "preToolUse",
    "postToolUse",
    "agentStop",
)
HOOK_TIMEOUT_SECONDS = 20  # CP008 §2: the app allows the tool when a hook times out
# Native ``matcher`` on ``preToolUse`` and ``postToolUse`` is enabled by default after the
# Desktop App 1.8.0 probe confirmed 0 process spawns for unmatched tools and individual toolName
# dispatch on parallel calls (CP008 §5). Set ``TSW_COPILOT_NATIVE_MATCHER=0`` to opt out.
NATIVE_MATCHER_ENV = "TSW_COPILOT_NATIVE_MATCHER"
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def native_matcher_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Whether native ``matcher`` emission is enabled (True by default; set
    ``TSW_COPILOT_NATIVE_MATCHER=0`` to fall back to PowerShell-only filtering)."""
    source = os.environ if env is None else env
    raw = source.get(NATIVE_MATCHER_ENV, "").strip().lower()
    return raw not in _FALSE_VALUES


def _reference_native_matcher(root: Path) -> bool:
    """Whether the rendered reference hooks file opted out of native matchers.

    Default True: a missing file or an older reference copy without the explicit opt-out marker
    (such as PR #168's default-off file) upgrades cleanly to native matchers, while an explicit
    ``TSW_COPILOT_NATIVE_MATCHER=0`` rollback persists across desktop sessions that do not
    inherit the install terminal's environment."""
    data, _ = _read_json(root / REF_HOOKS)
    hooks: Any = (data or {}).get("hooks")
    if not isinstance(hooks, dict):
        return True
    entries: Any = cast("dict[str, Any]", hooks).get("preToolUse")
    if not isinstance(entries, list) or not entries:
        return True
    first: Any = cast("list[Any]", entries)[0]
    if not isinstance(first, dict):
        return True
    return cast("dict[str, Any]", first).get("comment") != COMMENT_NO_MATCHER


def native_matcher_for(root: Path | None, env: Mapping[str, str] | None = None) -> bool:
    """Effective native-matcher choice: explicit ``TSW_COPILOT_NATIVE_MATCHER`` in ``env``
    takes precedence (``0`` disables, ``1`` enables); when unset, inherit an explicit rollback
    from the data directory's rendered reference copy, else default True (CP008 §5)."""
    source = os.environ if env is None else env
    if NATIVE_MATCHER_ENV in source and source[NATIVE_MATCHER_ENV].strip() != "":
        return native_matcher_enabled(source)
    return _reference_native_matcher(root) if root is not None else True


# The tools the tool hooks run for (CP008 §3.1, CP012 §2.1): the file edit tools (CC-B1, CC-B2)
# and the host control tools PreToolUse decides on; after a tool, the routine session's fetch
# and a worker's native question box. The PowerShell line filters on them (``HOOK_FILTERS``);
# the app's own ``matcher`` (a full match on the tool name) only with ``native_matcher``.
PRE_TOOL_TOOLS = (
    "create",
    "edit",
    "str_replace_editor",
    "write",
    "apply_patch",
    "create_session",
    "save_session_automation",
    "ask_user",
    "answer_session_input",
    "create_pull_request",
)
POST_TOOL_TOOLS = ("workiq-fetch", "ask_user")
MATCHERS = {"preToolUse": "|".join(PRE_TOOL_TOOLS), "postToolUse": "|".join(POST_TOOL_TOOLS)}
# Hooks the PowerShell line answers ``{}`` without starting Python unless the input matches: the
# same tools, whether or not the app filters by ``matcher`` too; a ``preToolUse`` batch has no
# top-level ``toolName`` and always goes on (each call is then decided in Python).
HOOK_FILTERS = {
    "preToolUse": rf'"toolName"\s*:\s*"(?:{MATCHERS["preToolUse"]})"|"toolCalls"\s*:',
    "postToolUse": rf'"toolName"\s*:\s*"(?:{MATCHERS["postToolUse"]})"',
    "preMcpToolCall": rf'"serverName"\s*:\s*"{MCP_SERVER}"',
}
COMMENT = "TaskSteward (tsw host render / tsw setup install); edits are overwritten"
COMMENT_NO_MATCHER = (
    "TaskSteward (tsw host render / tsw setup install; native matcher off); edits are overwritten"
)
# The app's executable and the lowest version this host is designed for (CP001 §3.1).
APP_EXE = Path("Programs") / "GitHub Copilot" / "github.exe"
APP_NAMES = ("github.exe", "github")
MIN_APP_VERSION = (1, 5, 0)
# How ``find_claude`` looks for the app, for the install's message when no host is found.
APP_SEARCH = (
    "GitHub Copilot app：先找 %LOCALAPPDATA%\\Programs\\GitHub Copilot\\github.exe，"
    "再找 PATH 中的 github（安装 GitHub Copilot app 1.5.0 或更高）"
)
RULE_NAMES: tuple[str, ...] = ()  # the app has no standing permission rules (CP008 §4)


# ---------------------------------------------------------------------- places


def copilot_home(env: Mapping[str, str]) -> Path:
    explicit = env.get("COPILOT_HOME")
    if explicit:
        return Path(explicit).expanduser()
    profile = env.get("USERPROFILE") or env.get("HOME")
    return (Path(profile) if profile else Path.home()) / ".copilot"


def hooks_path(env: Mapping[str, str]) -> Path:
    return copilot_home(env) / "hooks" / HOOKS_FILE


def mcp_path(env: Mapping[str, str]) -> Path:
    return copilot_home(env) / MCP_FILE


def launcher(checkout: Path | None = None) -> Path:
    return (checkout or CHECKOUT) / "plugin" / "bin" / "tsw_launch.py"


# ---------------------------------------------------------------------- the wiring


def _ps(value: str) -> str:
    """A PowerShell single-quoted string."""
    return "'" + value.replace("'", "''") + "'"


def powershell_line(event: str, home: Path, python: str, checkout: Path | None = None) -> str:
    """The hook command for ``event``: the input to tsw, its answer out; ``{}`` on any failure."""
    skip = HOOK_FILTERS.get(event)
    guard = (
        f"$o = $i | & {_ps(python)} -X utf8 {_ps(str(launcher(checkout)))} guard {event} "
        "--host copilot --fallback '{}' 2>$null; "
        'if ($LASTEXITCODE -eq 0 -and $o) { [Console]::Out.Write(($o -join "`n")) } '
        "else { [Console]::Out.Write('{}') }"
    )
    parts = [
        "try {",
        "$u = New-Object System.Text.UTF8Encoding $false;",
        "[Console]::InputEncoding = $u; [Console]::OutputEncoding = $u; $OutputEncoding = $u;",
        "$i = [Console]::In.ReadToEnd();",
    ]
    if skip:
        parts.append(f"if ($i -notmatch {_ps(skip)}) {{ [Console]::Out.Write('{{}}'); exit 0 }};")
    parts += [
        f"$env:TSW_HOME = {_ps(str(home))}; $env:TSW_HOST = 'copilot';",
        guard,
        "} catch { [Console]::Out.Write('{}') }; exit 0",
    ]
    return " ".join(parts)


def bash_line(event: str, home: Path, python: str, checkout: Path | None = None) -> str:
    """The same for a POSIX shell (the app on other systems; tsw targets Windows)."""
    from shlex import quote  # noqa: PLC0415

    run = (
        f"TSW_HOME={quote(str(home))} TSW_HOST=copilot {quote(python)} -X utf8 "
        f"{quote(str(launcher(checkout)))} guard {event} --host copilot --fallback '{{}}'"
    )
    return f"out=$({run} 2>/dev/null) && [ -n \"$out\" ] && printf '%s' \"$out\" || printf '{{}}'"


def hook_entry(
    event: str,
    home: Path,
    python: str,
    checkout: Path | None = None,
    *,
    native_matcher: bool = True,
) -> dict[str, Any]:
    """One event's hook; with ``native_matcher`` (default True, CP008 §5), emits the app's own
    ``matcher`` for tool events while keeping the PowerShell filter as a fallback for runtimes
    that ignore ``matcher`` and keeping the inline wrapper for fail-open safety."""
    entry: dict[str, Any] = {"type": "command"}
    if native_matcher and event in MATCHERS:
        entry["matcher"] = MATCHERS[event]
    comment = COMMENT if (native_matcher or event not in MATCHERS) else COMMENT_NO_MATCHER
    entry.update(
        {
            "powershell": powershell_line(event, home, python, checkout),
            "bash": bash_line(event, home, python, checkout),
            "timeoutSec": HOOK_TIMEOUT_SECONDS,
            "comment": comment,
        }
    )
    return entry


def hooks_config(
    home: Path, python: str, checkout: Path | None = None, *, native_matcher: bool = True
) -> dict[str, Any]:
    """tsw's personal hooks file (CP012 §2.1); ``native_matcher`` as :func:`hook_entry`."""
    return {
        "version": 1,
        "hooks": {
            event: [hook_entry(event, home, python, checkout, native_matcher=native_matcher)]
            for event in HOOK_EVENTS
        },
    }


def mcp_server(home: Path, python: str, checkout: Path | None = None) -> dict[str, Any]:
    """tsw's MCP server as the app's ``mcp-config.json`` lists it (CP006 §1)."""
    root = checkout or CHECKOUT
    return {
        "type": "local",
        "command": python,
        "args": ["-X", "utf8", str(launcher(root)), "mcp"],
        "env": {"TSW_HOST": "copilot", "TSW_REPO": str(root), "TSW_HOME": str(home)},
        "tools": ["*"],
    }


def _dump(data: Mapping[str, Any]) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_reference(root: Path, env: Mapping[str, str] | None = None) -> list[Path]:
    """The reference copy in the data directory (``tsw host render``), with the Python the
    installed wiring of this data directory runs (else the reference's, else this one)."""
    source = os.environ if env is None else env
    chosen = python_for(root, source)
    native = native_matcher_for(root, source)
    hooks = root / REF_HOOKS
    mcp = root / REF_MCP
    atomic_write(hooks, _dump(hooks_config(root, chosen, native_matcher=native)))
    atomic_write(mcp, _dump({"mcpServers": {MCP_SERVER: mcp_server(root, chosen)}}))
    return [hooks, mcp]


def _read_json(path: Path) -> tuple[dict[str, Any] | None, bool]:
    """A JSON object file: (its content, whether it exists); (None, True) when unreadable."""
    if not path.is_file():
        return {}, False
    try:
        loaded: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, True
    return (cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else None), True


def _servers(data: Mapping[str, Any]) -> dict[str, Any]:
    found: Any = data.get("mcpServers")
    return dict(cast("dict[str, Any]", found)) if isinstance(found, dict) else {}


def _server_python(server: object) -> str | None:
    if isinstance(server, dict):
        command = cast("dict[str, Any]", server).get("command")
        if isinstance(command, str) and command:
            return command
    return None


def python_for(root: Path, env: Mapping[str, str]) -> str:
    """The Python tsw's wiring of the data directory ``root`` runs: the installed one's when it
    is this data directory's, else the reference copy's, else the running one."""
    installed = _installed_home(env)
    if installed is not None and _same(installed, root):
        data, _ = _read_json(mcp_path(env))
        found = _server_python(_servers(data or {}).get(MCP_SERVER))
        if found:
            return found
    data, _ = _read_json(root / REF_MCP)
    return _server_python(_servers(data or {}).get(MCP_SERVER)) or sys.executable


def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))


def _installed_home(env: Mapping[str, str]) -> Path | None:
    """The data directory the installed MCP server names, if tsw's server is installed."""
    data, _ = _read_json(mcp_path(env))
    server: Any = _servers(data or {}).get(MCP_SERVER)
    if not isinstance(server, dict):
        return None
    found: Any = cast("dict[str, Any]", server).get("env")
    value = cast("dict[str, Any]", found).get("TSW_HOME") if isinstance(found, dict) else None
    return Path(value) if isinstance(value, str) and value else None


def wiring_state(env: Mapping[str, str], home: Path, python: str) -> dict[str, Any]:
    """Whether the app's copy of tsw's hooks and MCP server is what ``home`` and ``python``
    need: the differences, by piece."""
    wanted_hooks = hooks_config(home, python, native_matcher=native_matcher_for(home, env))
    wanted_server = mcp_server(home, python)
    hooks, _ = _read_json(hooks_path(env))
    mcp, readable = _read_json(mcp_path(env))
    diff: list[dict[str, Any]] = []
    if hooks != wanted_hooks:
        diff.append({"key": "hooks", "file": str(hooks_path(env)), "state": "differs"})
    if mcp is None and readable:
        diff.append({"key": "mcp", "file": str(mcp_path(env)), "state": "unreadable"})
    elif _servers(mcp or {}).get(MCP_SERVER) != wanted_server:
        diff.append({"key": "mcp", "file": str(mcp_path(env)), "state": "differs"})
    return {"diff": diff, "hooks": str(hooks_path(env)), "mcp": str(mcp_path(env))}


def _backup(path: Path, backups: Path) -> str | None:
    if not path.is_file():
        return None
    backups.mkdir(parents=True, exist_ok=True)
    target = backups / f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}.bak"
    shutil.copy2(path, target)
    return str(target)


def write_wiring(
    env: Mapping[str, str],
    home: Path,
    python: str,
    backups: Path | None = None,
    checkout: Path | None = None,
) -> dict[str, Any]:
    """Put tsw's hooks file and MCP server into the app's personal configuration; ``checkout``
    is the product checkout they run (this one by default; a live run's branch build).

    Both files are read and backed up before either is written, and the hooks file is put
    back when the MCP write fails: never hooks of one data directory with the MCP server of
    another (review of PR #140)."""
    hooks = hooks_path(env)
    path = mcp_path(env)
    data, existed = _read_json(path)
    if data is None:
        raise ValueError(f"{path} 不是合法的 JSON，没有修改")
    previous = hooks.read_bytes() if hooks.is_file() else None
    backup = _backup(path, backups) if (existed and backups is not None) else None
    hooks_backup = _backup(hooks, backups) if backups is not None else None
    servers = _servers(data)
    servers[MCP_SERVER] = mcp_server(home, python, checkout)
    native = native_matcher_for(home, env)
    atomic_write(hooks, _dump(hooks_config(home, python, checkout, native_matcher=native)))
    try:
        atomic_write(path, _dump({**data, "mcpServers": servers}))
    except OSError:
        if previous is None:
            hooks.unlink(missing_ok=True)
        else:
            atomic_write(hooks, previous)
        raise
    return {"hooks": str(hooks), "mcp": str(path), "backup": backup, "hooks_backup": hooks_backup}


def wired_for(env: Mapping[str, str], home: Path) -> dict[str, bool]:
    """Which installed pieces still belong to ``home``: the hooks file sets it as
    ``TSW_HOME``, the MCP server names it."""
    data, _ = _read_json(hooks_path(env))
    lines: list[str] = []
    events: Any = (data or {}).get("hooks")
    for entries in cast("dict[str, Any]", events).values() if isinstance(events, dict) else ():
        for entry in cast("list[Any]", entries) if isinstance(entries, list) else ():
            fields = cast("dict[str, Any]", entry) if isinstance(entry, dict) else {}
            line: Any = fields.get("powershell")
            if isinstance(line, str):
                lines.append(line)
    found = _installed_home(env)
    marker = f"$env:TSW_HOME = {_ps(str(home))};"
    return {
        "hooks": bool(lines) and all(marker in line for line in lines),
        "mcp": found is not None and _same(found, home),
    }


def remove_wiring(
    env: Mapping[str, str], backups: Path | None = None, home: Path | None = None
) -> dict[str, Any]:
    """Take tsw's hooks file and MCP server out of the app's configuration; with ``home``, only
    the pieces that still belong to it (another install's wiring is kept)."""
    removed: list[str] = []
    kept: list[str] = []
    mine = wired_for(env, home) if home is not None else {"hooks": True, "mcp": True}
    hooks = hooks_path(env)
    if hooks.is_file() and mine["hooks"]:
        if backups is not None:
            _backup(hooks, backups)
        hooks.unlink()
        removed.append(str(hooks))
    elif hooks.is_file():
        kept.append(str(hooks))
    path = mcp_path(env)
    data, existed = _read_json(path)
    backup = None
    if existed and data is not None and MCP_SERVER in _servers(data) and not mine["mcp"]:
        kept.append(f"{path}#{MCP_SERVER}")
    elif existed and data is not None and MCP_SERVER in _servers(data):
        backup = _backup(path, backups) if backups is not None else None
        servers = _servers(data)
        del servers[MCP_SERVER]
        atomic_write(path, _dump({**data, "mcpServers": servers}))
        removed.append(f"{path}#{MCP_SERVER}")
    return {"removed": removed, "kept": kept, "backup": backup}


# ---------------------------------------------------------------------- after a render


def update_wiring(env: Mapping[str, str]) -> dict[str, Any]:
    """After ``tsw host render``: bring the installed wiring to the reference copy the render
    wrote (``HostIntegration.update_plugin``), when tsw's wiring is installed at all."""
    home = _installed_home(env)
    if home is None:
        return {
            "updated": False,
            "note": "Copilot app 中还没有 tsw 的 hooks 与 MCP：运行 tsw setup install（或 "
            "tsw host install-hint 看手工步骤）",
        }
    python = python_for(home, env)
    state = wiring_state(env, home, python)
    if not state["diff"]:
        return {"updated": False, "current": True, "home": str(home)}
    try:
        report = write_wiring(env, home, python)
    except (OSError, ValueError) as exc:
        return {"updated": False, "current": False, "note": str(exc)}
    return {
        "updated": True,
        "current": True,
        "home": str(home),
        **report,
        "next": (
            "Copilot app 中新建会话自动使用新的 hooks 与 MCP；"
            "已有主会话输入 /mcp reload 原地重载 MCP（不重载已有会话的 hooks，CP030 §1）"
        ),
    }


def installed_copies(env: Mapping[str, str]) -> list[dict[str, Any]]:
    """The installed wiring and whether it is current (``tsw host status`` and the update)."""
    home = _installed_home(env)
    if home is None:
        return []
    python = python_for(home, env)
    state = wiring_state(env, home, python)
    return [
        {
            "path": state["hooks"],
            "version": "copilot-wiring",
            "current": not state["diff"],
            "differs": [d["key"] for d in state["diff"]],
        }
    ]


def session_hint(env: Mapping[str, str]) -> str | None:
    """Told to a session at its start when the installed wiring is not the rendered one."""
    copies = installed_copies(env)
    if copies and not copies[0]["current"]:
        return (
            "tsw 在 Copilot app 中的 hooks 或 MCP 配置与数据目录 copilot/plugin/ 中的不一致"
            f"（{', '.join(copies[0]['differs'])}）："
            "请主会话运行 tsw host render（tsw-update skill）。"
        )
    return None


# ---------------------------------------------------------------------- tsw setup


def find_claude(env: Mapping[str, str], explicit: str | None = None) -> str | None:
    """The app's executable (the ``plugin`` step's prerequisite, CP006 §5 item 1); the name is
    the step interface's."""
    # ``--claude`` (setup.ps1 passes the Claude Code it found) names this app only when it is
    # the app's own executable.
    if explicit and Path(explicit).is_file() and Path(explicit).name.lower() in APP_NAMES:
        return explicit
    local = env.get("LOCALAPPDATA")
    if local and (Path(local) / APP_EXE).is_file():
        return str(Path(local) / APP_EXE)
    found = shutil.which("github", path=env.get("PATH"))
    return found


def app_version(executable: str) -> tuple[int, ...] | None:
    """The app's product version from its executable (Windows file version)."""
    if os.name != "nt":
        return None
    script = f"(Get-Item {_ps(executable)}).VersionInfo.ProductVersion"
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            creationflags=no_window(),
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    parts: list[int] = []
    for piece in out.split("."):
        if not piece.isdigit():
            break
        parts.append(int(piece))
    return tuple(parts) or None


def app_warning(executable: str | None) -> str | None:
    """A warning for ``tsw setup check`` when the app is older than this host is designed for
    (CP006 §5 item 1); None when it is new enough or its version cannot be read."""
    if not executable:
        return None
    found = app_version(executable)
    if found is None or found >= MIN_APP_VERSION:
        return None
    shown = ".".join(map(str, found))
    wanted = ".".join(map(str, MIN_APP_VERSION))
    return (
        f"copilot：GitHub Copilot app 为 {shown}，"
        f"tsw 的 Copilot 宿主按 {wanted} 或更高设计；先升级 app"
    )


def desired_env(home: Path, python: str) -> dict[str, str]:
    """What the ``user_settings`` step installs for: the data directory and the Python."""
    return {"TSW_HOME": str(home), "TSW_PYTHON": python}


def plugin_state(env: Mapping[str, str], checkout: Path) -> dict[str, Any]:
    """The ``plugin`` step: nothing to install for this host (the wiring is the
    ``user_settings`` step); the copies are the installed wiring."""
    copies = installed_copies(env)
    return {
        "marketplace": None,
        "installed": bool(copies),
        "points_at_checkout": True,
        "current": all(c["current"] for c in copies),
        "copies": copies,
        "checkout": str(checkout),
    }


def plugin_actions(state: Mapping[str, Any], checkout: Path) -> list[str]:
    del state, checkout
    return []


def install_plugin(env: Mapping[str, str], claude: str, checkout: Path) -> dict[str, Any]:
    del env, claude, checkout
    return {"ok": True, "after": {}, "note": "Copilot app 不安装插件包（CP006 §1）"}


# The ``plugin`` step installs nothing on this host: removing it needs no app (the uninstall
# goes on to the wiring even when the app is gone).
PLUGIN_NEEDS_APP = False


def remove_plugin(env: Mapping[str, str], claude: str, owned: Mapping[str, Any]) -> dict[str, Any]:
    del env, claude, owned
    return {"ok": True, "ran": [], "notes": ["Copilot app 没有安装插件包"]}


def settings_path(env: Mapping[str, str]) -> Path:
    return hooks_path(env)


def read_settings(env: Mapping[str, str]) -> tuple[dict[str, Any] | None, bool]:
    """The installed wiring as the ``user_settings`` step compares it."""
    data, existed = _read_json(mcp_path(env))
    if data is None:
        return None, existed
    hooks, _ = _read_json(hooks_path(env))
    explicit = (
        native_matcher_enabled(env)
        if NATIVE_MATCHER_ENV in env and env[NATIVE_MATCHER_ENV].strip() != ""
        else None
    )
    return {
        "hooks": hooks,
        "mcpServers": _servers(data),
        "native_matcher": explicit,
    }, existed


def settings_diff(
    data: Mapping[str, Any], values: Mapping[str, str], rules: Sequence[str]
) -> list[dict[str, Any]]:
    del rules
    home, python = values.get("TSW_HOME"), values.get("TSW_PYTHON")
    if not home or not python:
        return []
    diff: list[dict[str, Any]] = []
    # The setup screens show each change as ``key：before → after`` (tsw/setup/interactive.py):
    # states, not the files' contents.
    explicit = data.get("native_matcher")
    if explicit is not None:
        native = bool(explicit)
    elif NATIVE_MATCHER_ENV in values and values[NATIVE_MATCHER_ENV].strip() != "":
        native = native_matcher_enabled(values)
    else:
        native = native_matcher_for(Path(home))
    hooks: Any = data.get("hooks")
    if hooks != hooks_config(Path(home), python, native_matcher=native):
        before = "missing" if hooks is None else "outdated"
        diff.append({"key": f"hooks/{HOOKS_FILE}", "before": before, "after": "current"})
    servers: Any = data.get("mcpServers")
    current = cast("dict[str, Any]", servers).get(MCP_SERVER) if isinstance(servers, dict) else None
    if current != mcp_server(Path(home), python):
        before = "missing" if current is None else "outdated"
        diff.append(
            {"key": f"{MCP_FILE}#mcpServers.{MCP_SERVER}", "before": before, "after": "current"}
        )
    return diff


def settings_ownership(env: Mapping[str, str]) -> dict[str, Any]:
    data, _ = _read_json(mcp_path(env))
    return {
        "hooks_before": hooks_path(env).is_file(),
        "server_before": MCP_SERVER in _servers(data or {}),
        "rules_before": [],
    }


def apply_user_settings(
    env: Mapping[str, str],
    values: Mapping[str, str],
    rules: Sequence[str],
    backups: Path,
) -> dict[str, Any]:
    del rules
    home, python = Path(values["TSW_HOME"]), values["TSW_PYTHON"]
    report = write_wiring(env, home, python, backups)
    # Keep the rendered reference copy aligned with an explicit matcher switch even when
    # ``setup install`` skips re-rendering on the same commit (F17).
    if (home / REF_HOOKS).is_file():
        write_reference(home, env)
    return {
        "file": report["mcp"],
        "changed": ["hooks", f"mcpServers.{MCP_SERVER}"],
        "backup": report["backup"],
    }


def remove_user_settings(
    env: Mapping[str, str], owned: Mapping[str, Any], backups: Path
) -> dict[str, Any]:
    # Only what still belongs to the data directory this install wrote (``written_env``):
    # wiring another install or a live run put there since is kept.
    written: Any = owned.get("written_env")
    found = cast("dict[str, Any]", written).get("TSW_HOME") if isinstance(written, dict) else None
    home = Path(found) if isinstance(found, str) and found else None
    report = remove_wiring(env, backups, home)
    return {
        "file": str(mcp_path(env)),
        "changed": report["removed"],
        "kept": report["kept"],
        "backup": report["backup"],
    }


def manual_settings_text(env_values: Mapping[str, str], rules: Sequence[str]) -> str:
    del rules
    home_raw = env_values.get("TSW_HOME")
    home = Path(home_raw or "<数据目录>")
    python = env_values.get("TSW_PYTHON") or "<python>"
    native = (
        native_matcher_enabled(env_values)
        if NATIVE_MATCHER_ENV in env_values and env_values[NATIVE_MATCHER_ENV].strip() != ""
        else native_matcher_for(Path(home_raw) if home_raw else None)
    )
    return "\n".join(
        [
            f"把下面的内容写成 %USERPROFILE%\\.copilot\\hooks\\{HOOKS_FILE}：",
            _dump(hooks_config(home, python, native_matcher=native)).decode("utf-8"),
            f"再把 mcpServers.{MCP_SERVER} 合并进 %USERPROFILE%\\.copilot\\{MCP_FILE}：",
            _dump({"mcpServers": {MCP_SERVER: mcp_server(home, python)}}).decode("utf-8"),
        ]
    )


def user_auto_rules(env: Mapping[str, str]) -> list[str] | None:
    del env
    return []


def stale_reference(root: Path) -> bool:
    """Whether the data directory lacks the reference copy (a render is due)."""
    return not all((root / p).is_file() for p in (REF_HOOKS, REF_MCP))


# What ``tsw setup check`` says when this host is chosen and its app is not found.
APP_MISSING = f"copilot：找不到 GitHub Copilot app（{APP_SEARCH}）"
