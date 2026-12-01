"""Installing tsw into the user's Codex: what ``tsw setup`` runs for a Codex data directory
(CX006 §8, T371 S3).

The plugin is the one ``tsw host render`` generates in the data directory (CX006 §3.1): the local
marketplace ``task-steward-local`` is registered with ``codex plugin marketplace add`` and the
plugin installed with ``codex plugin add`` (which copies it into Codex's plugin cache; run again,
it refreshes the copy). The T369 POC's user entry ``[mcp_servers.tsw]`` in Codex's
``config.toml`` would clash with the plugin's ``tsw`` server: it is removed, after a backup next to
the file, and nothing else in the file is touched (:func:`without_tsw_tables`). Trusting the
plugin's hooks stays with the user (CX006 §4.3).

The command lines' JSON (codex-cli 0.163.0, measured in an isolated ``CODEX_HOME``):
``plugin marketplace list --json`` → ``{"marketplaces": [{"name", "root"}]}``;
``plugin list --json`` → ``{"installed": [{"pluginId", "enabled", "source": {"path"}, …}]}``;
``plugin marketplace add`` refuses a name already added from another source. ``login status``
exits 0 when logged in; its output can show part of an API key and is never passed on. The
app-server's ``hooks/list`` gives each hook's ``pluginId`` and ``trustStatus`` (``managed``,
``untrusted``, ``trusted``, ``modified``); ``mcpServerStatus/list`` each server's ``pluginId``.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from tsw.errors import TswError
from tsw.events import utc_now
from tsw.host.codex_host import (
    MARKETPLACE,
    MARKETPLACE_DIR,
    PLUGIN,
    PLUGIN_ID,
    PLUGIN_ROOT,
    codex_home,
)
from tsw.review.process import NO_WINDOW
from tsw.storage.fs import atomic_write

CONFIG_FILE = "config.toml"
TSW_TABLE = ("mcp_servers", "tsw")
COMMAND_TIMEOUT_SECONDS = 180
APP_SERVER_TIMEOUT_SECONDS = 60
TRUSTED = frozenset({"trusted", "managed"})
# The files of the plugin compared with Codex's cached copy.
CACHED = (
    Path(".codex-plugin") / "plugin.json",
    Path(".mcp.json"),
    Path("hooks") / "hooks.json",
)
TRUST_NOTE = (
    "在 Codex app 中信任 tsw 插件（task-steward）的 hooks（app 提示时选择信任，或在设置的 hooks "
    "中信任），然后完全退出并重新打开 Codex app：hooks 未被信任时不运行，tsw 的护栏只是提示"
)


# ---------------------------------------------------------------------- config.toml


@dataclass
class Removal:
    """What :func:`without_tsw_tables` found: the new text, the table headers it removed (key
    names only, ``[mcp_servers.tsw.env]``) and where ``mcp_servers.tsw`` is defined some other way
    (left alone): ``{"line", "key", "form"}`` with the line number, the key path and the form
    (``dotted key``, ``inline table`` or ``other``). Never a line's text: a value or a comment
    there can be a secret (T371 review r11 F17)."""

    text: str
    removed: list[str] = field(default_factory=list[str])
    unsupported: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    @property
    def changed(self) -> bool:
        return bool(self.removed)


def _key(text: str) -> tuple[list[str], int] | None:
    """A dotted TOML key at the start of ``text``: its parts and where it ends."""
    parts: list[str] = []
    i, n = 0, len(text)
    while True:
        while i < n and text[i] in " \t":
            i += 1
        if i >= n:
            return None
        c = text[i]
        if c == '"':
            j = i + 1
            buf: list[str] = []
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j : j + 2])
                    j += 2
                    continue
                buf.append(text[j])
                j += 1
            if j >= n:
                return None
            parts.append("".join(buf))
            i = j + 1
        elif c == "'":
            j = text.find("'", i + 1)
            if j < 0:
                return None
            parts.append(text[i + 1 : j])
            i = j + 1
        else:
            j = i
            while j < n and (text[j].isalnum() or text[j] in "_-"):
                j += 1
            if j == i:
                return None
            parts.append(text[i:j])
            i = j
        while i < n and text[i] in " \t":
            i += 1
        if i < n and text[i] == ".":
            i += 1
            continue
        return parts, i


def _header(line: str) -> list[str] | None:
    """The key of a table header line (``[a.b]`` or ``[[a.b]]``), else None."""
    stripped = line.strip()
    double = stripped.startswith("[[")
    inner = stripped[2:] if double else stripped[1:]
    found = _key(inner)
    if found is None:
        return None
    parts, end = found
    rest = inner[end:]
    close = "]]" if double else "]"
    if not rest.startswith(close):
        return None
    tail = rest[len(close) :].strip()
    return parts if not tail or tail.startswith("#") else None


class _Scanner:
    """Where a line leaves a TOML document: inside a multi-line string or an open array or
    inline table (a line there is never a table header)."""

    def __init__(self) -> None:
        self.multiline: str | None = None
        self.depth = 0

    @property
    def inside(self) -> bool:
        return self.multiline is not None or self.depth > 0

    def feed(self, line: str) -> None:
        i, n = 0, len(line)
        while i < n:
            if self.multiline is not None:
                end = line.find(self.multiline, i)
                if self.multiline == '"""':
                    while end > 0 and _escaped(line, end):
                        end = line.find('"""', end + 1)
                if end < 0:
                    return
                i = end + 3
                self.multiline = None
                continue
            c = line[i]
            if c == "#":
                return
            if c in "\"'":
                triple = c * 3
                if line.startswith(triple, i):
                    self.multiline = triple
                    i += 3
                    continue
                j = i + 1
                while j < n and line[j] != c:
                    j += 2 if c == '"' and line[j] == "\\" else 1
                i = j + 1
                continue
            if c in "[{":
                self.depth += 1
            elif c in "]}" and self.depth > 0:
                self.depth -= 1
            i += 1


def _escaped(line: str, at: int) -> bool:
    count, k = 0, at - 1
    while k >= 0 and line[k] == "\\":
        count += 1
        k -= 1
    return count % 2 == 1


def _shown(parts: list[str], double: bool = False) -> str:
    key = ".".join(parts)
    return f"[[{key}]]" if double else f"[{key}]"


def _form(text: str, end: int, key: list[str]) -> str:
    """How a key line defines its value: an inline table, a dotted key, or other."""
    rest = text[end:].lstrip()
    value = rest[1:].lstrip() if rest.startswith("=") else ""
    if value.startswith("{"):
        return "inline table"
    return "dotted key" if len(key) > 1 else "other"


def without_tsw_tables(text: str) -> Removal:
    """``text`` without the tables ``[mcp_servers.tsw]`` and its sub-tables (``[mcp_servers.tsw.
    env]`` …): each from its header to its last key line, with the blank lines right after it.
    Everything else stays as it was, byte for byte: comments, order, line endings. A key that
    defines ``mcp_servers.tsw`` outside such a table (a dotted key, an inline table) is reported
    in ``unsupported`` and left alone."""
    lines = text.splitlines(keepends=True)
    scanner = _Scanner()
    table: list[str] = []
    spans: list[tuple[int, int]] = []
    removed: list[str] = []
    unsupported: list[dict[str, Any]] = []
    start: int | None = None
    last = -1
    for index, line in enumerate(lines):
        continued = scanner.inside
        header = None if continued else (_header(line) if line.lstrip().startswith("[") else None)
        if header is not None:
            if start is not None:
                spans.append((start, last))
                start = None
            table = header
            if header[: len(TSW_TABLE)] == list(TSW_TABLE):
                start, last = index, index
                removed.append(_shown(header, line.lstrip().startswith("[[")))
            continue
        scanner.feed(line)
        stripped = line.strip()
        if continued or (stripped and not stripped.startswith("#")):
            last = index
            if not continued:
                found = _key(stripped)
                key, end = found if found else ([], 0)
                full = table + key
                if start is None and (
                    full[: len(TSW_TABLE)] == list(TSW_TABLE)
                    or (full == ["mcp_servers"] and "tsw" in stripped)
                ):
                    unsupported.append(
                        {
                            "line": index + 1,
                            "key": ".".join(full),
                            "form": _form(stripped, end, key),
                        }
                    )
    if start is not None:
        spans.append((start, last))
    drop: set[int] = set()
    for first, end in spans:
        drop.update(range(first, end + 1))
        k = end + 1
        while k < len(lines) and not lines[k].strip():
            drop.add(k)
            k += 1
    kept = "".join(line for index, line in enumerate(lines) if index not in drop)
    return Removal(kept, removed, unsupported)


def _parsed_matches(before: str, after: str) -> bool | None:
    """With ``tomllib`` (Python 3.11+): whether ``after`` is ``before`` without
    ``mcp_servers.tsw`` and nothing else; None when it cannot be checked."""
    try:
        # Python 3.11+; tsw runs on 3.10 too, where the check is skipped.
        tomllib: Any = importlib.import_module("tomllib")
    except ImportError:
        return None
    try:
        old: dict[str, Any] = tomllib.loads(before)
        new: dict[str, Any] = tomllib.loads(after)
    except ValueError:
        return False
    for data in (old, new):
        servers: Any = data.get("mcp_servers")
        if isinstance(servers, dict):
            cast("dict[str, Any]", servers).pop("tsw", None)
            if not servers:
                del data["mcp_servers"]
    return old == new


def config_path(env: Mapping[str, str]) -> Path:
    """Codex's user configuration: ``$CODEX_HOME/config.toml``, else ``~/.codex/config.toml``."""
    return codex_home(env) / CONFIG_FILE


def user_entry(env: Mapping[str, str]) -> dict[str, Any]:
    """The ``mcp_servers.tsw`` entry in Codex's user configuration, read only."""
    path = config_path(env)
    try:
        text = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return {"file": str(path), "exists": False, "tables": [], "unsupported": []}
    found = without_tsw_tables(text)
    return {
        "file": str(path),
        "exists": True,
        "tables": found.removed,
        "unsupported": found.unsupported,
    }


def remove_user_entry(env: Mapping[str, str]) -> dict[str, Any]:
    """Back up Codex's ``config.toml`` next to it and remove the ``mcp_servers.tsw`` tables
    (the T369 POC entry, CX006 §8 step 3); nothing else is written. Not changed when the entry is
    written another way or the result would not be the same document without it."""
    path = config_path(env)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {"changed": False, "file": str(path)}
    text = raw.decode("utf-8")
    found = without_tsw_tables(text)
    report: dict[str, Any] = {"changed": False, "file": str(path), "removed": found.removed}
    if found.unsupported:
        report["unsupported"] = found.unsupported
        report["note"] = (
            f"{path} 中以别的写法定义了 mcp_servers.tsw，没有自动删除：备份后手工删除它（它与 tsw "
            "插件的 tsw 服务器同名、会冲突）"
        )
        return report
    if not found.changed:
        return report
    if _parsed_matches(text, found.text) is False:
        report["note"] = f"删除后 {path} 不再是原来的配置减去 mcp_servers.tsw，没有修改：请手工删除"
        return report
    stamp = utc_now().replace(":", "").replace("-", "")
    backup = path.with_name(f"{path.name}.tsw-backup-{stamp}")
    shutil.copy2(path, backup)
    atomic_write(path, found.text.encode("utf-8"))
    report.update(changed=True, backup=str(backup))
    return report


# ---------------------------------------------------------------------- the codex command


def find_codex(env: Mapping[str, str]) -> str | None:
    return shutil.which("codex", path=env.get("PATH", os.defpath))


def run(codex: str, env: Mapping[str, str], *args: str) -> tuple[int, str]:
    """``codex <args>``: the exit code and the output (stdout, then stderr)."""
    try:
        proc = subprocess.run(
            [codex, *args],
            capture_output=True,
            creationflags=NO_WINDOW,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=dict(env),
            timeout=COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    return proc.returncode, f"{proc.stdout}\n{proc.stderr}".strip()


def tail(output: str, lines: int = 6) -> list[str]:
    return [line for line in output.splitlines() if line.strip()][-lines:]


def logged_in(codex: str, env: Mapping[str, str]) -> bool:
    """``codex login status`` exits 0 when logged in; its output is not kept (it may show part
    of an API key)."""
    code, _ = run(codex, env, "login", "status")
    return code == 0


def _json(output: str) -> dict[str, Any] | None:
    start = output.find("{")
    if start < 0:
        return None
    try:
        found: Any = json.loads(output[start:])
    except ValueError:
        try:
            found, _ = json.JSONDecoder().raw_decode(output[start:])
        except ValueError:
            return None
    return cast("dict[str, Any]", found) if isinstance(found, dict) else None


def norm_root(path: str) -> str:
    text = path[4:] if path.startswith("\\\\?\\") else path
    return os.path.normcase(os.path.normpath(text))


def marketplace_root(codex: str, env: Mapping[str, str]) -> tuple[bool, str | None]:
    """Whether the list could be read, and where ``task-steward-local`` is registered from."""
    code, output = run(codex, env, "plugin", "marketplace", "list", "--json")
    data = _json(output) if code == 0 else None
    if data is None:
        return False, None
    for entry in cast("list[Any]", data.get("marketplaces") or []):
        if isinstance(entry, dict):
            item = cast("dict[str, Any]", entry)
            if item.get("name") == MARKETPLACE:
                return True, str(item.get("root") or "")
    return True, None


def installed_plugin(codex: str, env: Mapping[str, str]) -> tuple[bool, dict[str, Any] | None]:
    """Whether the list could be read, and the installed ``task-steward@task-steward-local``."""
    code, output = run(codex, env, "plugin", "list", "--json")
    data = _json(output) if code == 0 else None
    if data is None:
        return False, None
    for entry in cast("list[Any]", data.get("installed") or []):
        if isinstance(entry, dict) and cast("dict[str, Any]", entry).get("pluginId") == PLUGIN_ID:
            return True, cast("dict[str, Any]", entry)
    return True, None


def cache_current(home_root: Path, env: Mapping[str, str]) -> bool:
    """Whether Codex's cached copy of the plugin equals the files rendered in the data
    directory (the version folder named by the rendered manifest)."""
    rendered = home_root / PLUGIN_ROOT
    try:
        manifest: Any = json.loads((rendered / CACHED[0]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    version = (
        str(cast("dict[str, Any]", manifest).get("version") or "")
        if isinstance(manifest, dict)
        else ""
    )
    cache = codex_home(env) / "plugins" / "cache" / MARKETPLACE / PLUGIN / version
    for relative in CACHED:
        try:
            if (rendered / relative).read_bytes() != (cache / relative).read_bytes():
                return False
        except OSError:
            return False
    return True


def state(home_root: Path, env: Mapping[str, str], codex: str) -> dict[str, Any]:
    """Read only: the marketplace, the plugin and the user entry as Codex has them now."""
    source = home_root / MARKETPLACE_DIR
    listed, root = marketplace_root(codex, env)
    if not listed:
        marketplace = "unknown"
    elif root is None:
        marketplace = "absent"
    elif norm_root(root) == norm_root(str(source)):
        marketplace = "same"
    else:
        marketplace = "other"
    read, plugin = installed_plugin(codex, env)
    where: Any = (plugin or {}).get("source")
    path = str(cast("dict[str, Any]", where).get("path") or "") if isinstance(where, dict) else ""
    ours = bool(path) and norm_root(path) == norm_root(str(home_root / PLUGIN_ROOT))
    return {
        "source": str(source),
        "marketplace": marketplace,
        "marketplace_root": root,
        "plugin_listed": read,
        "installed": plugin is not None,
        "enabled": bool((plugin or {}).get("enabled")),
        "plugin_source": path or None,
        "plugin_ours": ours,
        "cache_current": plugin is not None and cache_current(home_root, env),
        "user_entry": user_entry(env),
    }


# ---------------------------------------------------------------------- app-server


def app_server_status(home_root: Path, env: Mapping[str, str]) -> dict[str, Any]:
    """The plugin's hooks and its ``tsw`` server as the app-server lists them for a thread in
    the data directory (``hooks/list``, ``mcpServerStatus/list``)."""
    from tsw.review.codex import AppServer, resolve_executable  # noqa: PLC0415

    report: dict[str, Any] = {}
    try:
        codex = find_codex(env) or resolve_executable(None)
        server = AppServer(codex, cwd=str(home_root), env=env)
    except (TswError, OSError) as exc:
        return {"error": str(exc)}
    try:
        server.call(
            "initialize",
            {"clientInfo": {"name": "tsw_setup", "title": "TaskSteward setup", "version": "0"}},
            timeout=APP_SERVER_TIMEOUT_SECONDS,
        )
        server.notify("initialized")
        hooks: Any = server.call(
            "hooks/list", {"cwds": [str(home_root)]}, timeout=APP_SERVER_TIMEOUT_SECONDS
        )
        servers: Any = server.call("mcpServerStatus/list", {}, timeout=APP_SERVER_TIMEOUT_SECONDS)
    except (TswError, TimeoutError, OSError) as exc:
        report["error"] = str(exc)
        return report
    finally:
        with contextlib.suppress(OSError):
            server.close()
    listed: dict[str, Any] = cast("dict[str, Any]", hooks) if isinstance(hooks, dict) else {}
    running: dict[str, Any] = cast("dict[str, Any]", servers) if isinstance(servers, dict) else {}
    trust: dict[str, str] = {}
    for folder in cast("list[Any]", listed.get("data") or []):
        for hook in cast("list[Any]", cast("dict[str, Any]", folder).get("hooks") or []):
            item = cast("dict[str, Any]", hook)
            if item.get("pluginId") == PLUGIN_ID:
                trust[str(item.get("eventName"))] = str(item.get("trustStatus"))
    tsw_servers = [
        cast("dict[str, Any]", s).get("pluginId")
        for s in cast("list[Any]", running.get("data") or [])
        if isinstance(s, dict) and cast("dict[str, Any]", s).get("name") == "tsw"
    ]
    report["hooks"] = trust
    report["tsw_servers"] = tsw_servers
    return report
