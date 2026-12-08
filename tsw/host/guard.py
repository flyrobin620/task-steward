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
import sys
from collections.abc import Mapping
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
