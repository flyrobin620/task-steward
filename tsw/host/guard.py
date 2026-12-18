"""The hooks' entry (DN011 §3, DN049 §3.4): ``tsw guard <event> [--host <host>]`` reads the
hook input on stdin.

Only the entry is here: choose the host's hook codec, decode the input into a neutral event,
let the rules (:mod:`tsw.guard.rules`) decide and write the decision in the host's format. A
hook never breaks the session: any failure, in decoding, in the rules or in writing the answer,
allows the action with the host's own "allow" and reports the error on stderr (DN008 §8 rule 2).
That fallback lives here, in the core, because a host may stop a tool when its hook fails
(Copilot's ``preToolUse`` is fail-closed, CP008 §2).
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from tsw.guard.rules import Rules
from tsw.home import Home
from tsw.plugins import registry
from tsw.plugins.api import HookOutput


def events() -> list[str]:
    """Every hook event name a registered host's codec accepts (``tsw guard``'s choices)."""
    names: list[str] = []
    for host in registry.host_integrations().values():
        for name in sorted(host.hook_codec().events()):
            if name not in names:
                names.append(name)
    return names


def allow(event: str, host: str | None = None, fallback: str | None = None) -> HookOutput:
    """The host's "allow" for ``event``: what a skipped or failed hook prints. For a host this
    runtime does not know, the ``fallback`` its hook registration gave (``--fallback``), else
    nothing, as Claude Code's allow."""
    try:
        return registry.host(host).hook_codec().allow(event)
    except Exception:  # an unknown host
        return HookOutput(fallback or "")


def run(event: str, home: Home, env: Mapping[str, str], stdin: str, host: str | None = None) -> str:
    """Run one hook; returns what to print on stdout (possibly empty)."""
    return run_hook(event, home, env, stdin, host).stdout


def run_hook(
    event: str,
    home: Home,
    env: Mapping[str, str],
    stdin: str,
    host: str | None = None,
    *,
    fallback: str | None = None,
) -> HookOutput:
    """Run one hook: the host's output and exit code."""
    try:
        integration = registry.host(host)
        codec = integration.hook_codec()
        try:
            loaded: Any = json.loads(stdin) if stdin.strip() else {}
        except json.JSONDecodeError:
            loaded = {}
        payload = cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else {}
        own = codec.local(event, payload, home, env)
        if own is not None:
            return own
        hook = codec.decode(event, payload)
        decision = Rules(home, env, integration).run(hook)
        return codec.encode(hook, decision)
    except Exception as exc:  # a broken hook must not break the session
        print(f"tsw guard {event}: {exc}", file=sys.stderr)
        return allow(event, host, fallback)


# ``tsw guard``'s options that take a value; ``--json`` is the command line's and changes nothing.
_GUARD_OPTIONS = ("--home", "--host", "--fallback")


def _guard_args(argv: Sequence[str]) -> tuple[str, dict[str, str]]:
    """``<event> [--home DIR] [--host NAME] [--fallback TEXT]``, as ``tsw guard`` takes them;
    ValueError for anything else, which the full command line then reports."""
    event: str | None = None
    options: dict[str, str] = {}
    args = list(argv)
    while args:
        arg = args.pop(0)
        name, eq, value = arg.partition("=")
        if name in _GUARD_OPTIONS and name not in options:
            if not eq:
                if not args:
                    raise ValueError(arg)
                value = args.pop(0)
            options[name] = value
        elif arg == "--json":
            continue
        elif event is None and not arg.startswith("-"):
            event = arg
        else:
            raise ValueError(arg)
    if event is None or event not in events():
        raise ValueError(event)
    return event, options


def run_cli(argv: Sequence[str]) -> int:
    """``tsw guard`` without the command line (``plugin/bin/tsw_launch.py`` calls it): the same
    options, data directory and answers as :func:`tsw.cli._cmd_guard`, without importing
    ``tsw.cli`` or reading the configuration a second time, so a hook that the rules decide by
    path alone stays cheap (decision 0008, DN008 §5 rule 3). Arguments it does not take, and a
    data directory that cannot be opened, go to the full command line, which reports them as
    before."""
    from tsw.home import open_home, resolve_home  # noqa: PLC0415 - kept off the import of guard
    from tsw.host.version import REPO_ROOT  # noqa: PLC0415

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    try:
        event, options = _guard_args(argv)
        home_arg = options.get("--home")
        root = Path(home_arg) if home_arg else resolve_home(repo_root=REPO_ROOT)
        host, fallback = options.get("--host"), options.get("--fallback")
        home = open_home(root) if (root / "tsw-home.json").is_file() else None
    except Exception:  # the command line's own messages and exit codes
        from tsw.cli import main  # noqa: PLC0415

        return main(["guard", *argv])
    if home is None:
        # The plugin is installed but this machine has no data directory: the host's "allow".
        output = allow(event, host, fallback)
    else:
        output = run_hook(event, home, dict(os.environ), sys.stdin.read(), host, fallback=fallback)
    if output.stdout:
        print(output.stdout)
    return output.exit_code
