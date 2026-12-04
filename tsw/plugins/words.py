"""The host's words in what the core tells the model (DN049 §3.6).

Texts the core generates for sessions (the routine session's instructions, a spare's prompt, the
messages forwarded between sessions, tool descriptions) name host tools: which tool sends a
message, archives a session, sets a timer. They take those names from the host's vocabulary
(``HostIntegration.vocabulary()``) through :func:`w`. The host is the data directory's
(``plugins.host_integration``): the entries that know the configuration set it for the call
(:func:`using`: a machine tool through ``run_tool``, a hook through the guard's rules, an MCP
call through the server); without one the default host's words are used.
"""

from __future__ import annotations

import re
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, cast

from tsw.plugins import registry
from tsw.plugins.api import HostIntegration

_HOST: ContextVar[HostIntegration | None] = ContextVar("tsw_host_words", default=None)
# The process's host, when an entry knows it for the whole process (the command line, the MCP
# server, the Dashboard service, the install): used where no call set one.
_PROCESS: list[HostIntegration] = []
# ``{w:key}`` in a text that is not an f-string (tool descriptions, schema descriptions).
_TOKEN = re.compile(r"\{w:([a-z_]+)\}")


def current() -> HostIntegration:
    """The host whose words are used now."""
    return _HOST.get() or (_PROCESS[0] if _PROCESS else registry.host())


def adopt(host: HostIntegration) -> None:
    """Use ``host``'s words in this process wherever no call chose a host."""
    _PROCESS[:] = [host]


def adopt_config(config: Any) -> None:
    """:func:`adopt` the host of a configuration; an unreadable one keeps the default."""
    try:
        adopt(registry.configured_host(config))
    except Exception:  # the default host's words
        return


@contextmanager
def using(host: HostIntegration | None) -> Generator[None]:
    """Use ``host``'s words inside the block (None keeps the current host)."""
    if host is None:
        yield
        return
    token = _HOST.set(host)
    try:
        yield
    finally:
        _HOST.reset(token)


def using_config(config: Any) -> Any:
    """:func:`using` the host of a configuration (``plugins.host_integration``)."""
    return using(registry.configured_host(config))


def w(key: str) -> str:
    """The current host's word for ``key``: a tool name or a phrase."""
    return current().vocabulary().word(key)


def fill(text: str) -> str:
    """``text`` with every ``{w:key}`` replaced by the current host's word."""
    return _TOKEN.sub(lambda m: w(m.group(1)), text)


def fill_all(value: Any) -> Any:
    """:func:`fill` every string in a JSON value (a tool's schema)."""
    if isinstance(value, str):
        return fill(value)
    if isinstance(value, list):
        return [fill_all(v) for v in cast("list[Any]", value)]
    if isinstance(value, dict):
        return {k: fill_all(v) for k, v in cast("dict[str, Any]", value).items()}
    return value
