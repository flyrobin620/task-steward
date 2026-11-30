"""``tsw host render`` for the data directory's main host (DN006 §6.2, CX006 §2).

A data directory renders for one host: ``plugins.host_integration`` picks the Claude Code files
(``CLAUDE.md``, ``.claude/skills``) or the Codex ones (``AGENTS.md``, ``.agents/skills``, the
generated plugin), never both, so two main sessions never both believe they orchestrate. Each
render records the files it wrote in ``tsw-home.json`` (``host_files``); after a switch of host
the next render removes the files the other host's render wrote, and only those. Files merged
with the user's own content (Claude Code's ``.claude/settings.json``) are never recorded, so never
removed; the worker instructions ``roles/worker.md`` belong to every host and are rewritten.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from tsw.config import load_config
from tsw.home import MARKER, Home
from tsw.host import claude_code, codex_host
from tsw.host.plugin_copy import update as update_claude_plugin
from tsw.storage.fs import atomic_write

DEFAULT_HOST = "claude-code"
KEY = "host_files"  # in tsw-home.json: {"host": …, "files": [paths relative to the data dir]}
# Shared by every host's render, or merged with the user's own content: never removed.
KEPT = frozenset({"roles/worker.md", ".claude/settings.json"})


def current_host(home: Home) -> str:
    """The data directory's main host; the default when the configuration cannot be read."""
    try:
        host = load_config(home).get("plugins.host_integration")
    except (OSError, ValueError):
        return DEFAULT_HOST
    return host if host in ("claude-code", "codex") else DEFAULT_HOST


def _relative(home: Home, path: Path) -> str | None:
    try:
        return path.resolve().relative_to(home.root.resolve()).as_posix()
    except ValueError:
        return None


def _recorded(home: Home) -> dict[str, Any]:
    try:
        marker: Any = json.loads((home.root / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    fields = cast("dict[str, Any]", marker) if isinstance(marker, dict) else {}
    found: Any = fields.get(KEY)
    return cast("dict[str, Any]", found) if isinstance(found, dict) else {}


def _record(home: Home, host: str, files: list[str]) -> None:
    path = home.root / MARKER
    marker: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    marker[KEY] = {"host": host, "files": sorted(files)}
    atomic_write(path, (json.dumps(marker, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def _remove(home: Home, relative: str) -> bool:
    """Remove one file an earlier render wrote, and the folders it leaves empty up to the data
    directory; a path outside it, or not a plain file, is left alone."""
    target = home.root / relative
    if _relative(home, target) != relative or target.is_symlink() or not target.is_file():
        return False
    target.unlink()
    folder = target.parent
    while folder != home.root and _relative(home, folder) is not None:
        try:
            folder.rmdir()  # only when empty
        except OSError:
            break
        folder = folder.parent
    return True


def render(
    home: Home,
    host: str | None = None,
    *,
    python: str | None = None,
    checkout: Path | None = None,
) -> dict[str, Any]:
    """Render for ``host`` (the configured one by default); returns what was written, what an
    earlier render for another host left and is now removed, and the host. ``python`` and
    ``checkout`` are what the Codex plugin runs (``tsw setup``'s; else this runtime's)."""
    chosen = host or current_host(home)
    if chosen == "codex":
        written = codex_host.render_instructions(home, python=python, checkout=checkout)
    else:
        written = claude_code.render_instructions(home)
    mine = [r for p in written if (r := _relative(home, p)) is not None and r not in KEPT]
    earlier = _recorded(home)
    removed: list[str] = []
    if earlier.get("host") not in (None, chosen):
        keep = set(mine)
        listed: list[Any] = list(earlier.get("files") or [])
        for relative in listed:
            if isinstance(relative, str) and relative not in keep and relative not in KEPT:
                with contextlib.suppress(OSError):
                    if _remove(home, relative):
                        removed.append(relative)
    _record(home, chosen, mine)
    return {"host": chosen, "written": written, "removed": removed}


def update_plugin(home: Home, env: Mapping[str, str], host: str | None = None) -> dict[str, Any]:
    """Keep the host's copy of the plugin current (DN006 §6.2 ``update_plugin``)."""
    if (host or current_host(home)) == "codex":
        return codex_host.update_plugin(home, env)
    return update_claude_plugin(env)


def restart_note(home: Home, default: str, host: str | None = None) -> str:
    """What render says last about reloading sessions, for the host rendered for."""
    return codex_host.RESTART if (host or current_host(home)) == "codex" else default
