"""The plugins this version ships, and choosing one by configuration (DN049 §3.1, DN006 §5).

Each entry names a module that exports ``register()`` returning a
:class:`~tsw.plugins.api.Registration`. The host plugins live in ``tsw/hosts/<host>/``; the
reviewers (direct one-shot sessions of no main host) register from where they are implemented.
The capability tables of :mod:`tsw.plugins.catalog` and the configuration's checks (DN003 §4)
are read from what these register, so a new host plugin needs only its package and its line
here (DN049 §5.1).

``TSW_PLUGINS`` (a ``os.pathsep``-separated list of importable modules) adds plugins outside
this list, for example the fake host the tests use (``tests/fixtures/fake_host``): every
process that runs the core (the command line, hooks, the MCP server) loads them the same way.
"""

from __future__ import annotations

import importlib
import os
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any

from tsw.errors import rejected
from tsw.plugins.api import (
    PLUGIN_API,
    HostIntegration,
    IdentityReader,
    Registration,
    SessionAdapter,
)

# The plugins shipped with this version, in order: an implementation named twice is taken from
# the first.
PLUGINS = (
    "tsw.hosts.claude_code",
    "tsw.hosts.codex",
    "tsw.hosts.copilot",
    "tsw.plugins.reviewers",
)
PLUGINS_ENV = "TSW_PLUGINS"
DEFAULT_HOST = "claude-code"


def _modules(env: Mapping[str, str]) -> tuple[str, ...]:
    extra = [m.strip() for m in env.get(PLUGINS_ENV, "").split(os.pathsep) if m.strip()]
    return (*PLUGINS, *(m for m in extra if m not in PLUGINS))


@lru_cache(maxsize=8)
def _load(modules: tuple[str, ...]) -> tuple[Registration, ...]:
    found: list[Registration] = []
    for name in modules:
        module: Any = importlib.import_module(name)
        registration = module.register()
        if not isinstance(registration, Registration):
            raise TypeError(f"插件 {name} 的 register() 没有返回 Registration")
        if registration.plugin_api != PLUGIN_API:
            # DN006 §5.2: a plugin built for another interface version is not loaded.
            raise rejected(
                f"插件 {registration.name} 的 plugin_api 为 {registration.plugin_api}，"
                f"本版本为 {PLUGIN_API}",
                reason="plugin_api_mismatch",
                plugin=registration.name,
            )
        found.append(registration)
    return tuple(found)


def loaded_key(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Which plugins are loaded now: the tables read from them are made again when it changes."""
    return _modules(os.environ if env is None else env)


def registrations(env: Mapping[str, str] | None = None) -> tuple[Registration, ...]:
    return _load(_modules(os.environ if env is None else env))


def host_integrations(env: Mapping[str, str] | None = None) -> dict[str, HostIntegration]:
    result: dict[str, HostIntegration] = {}
    for registration in registrations(env):
        for name, host in registration.host_integrations.items():
            result.setdefault(name, host)
    return result


def session_adapters(env: Mapping[str, str] | None = None) -> dict[str, SessionAdapter]:
    result: dict[str, SessionAdapter] = {}
    for registration in registrations(env):
        for name, adapter in registration.sessions.items():
            result.setdefault(name, adapter)
    return result


def permission_names(env: Mapping[str, str] | None = None) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for registration in registrations(env):
        for host, names in registration.permission_names.items():
            result.setdefault(host, dict(names))
    return result


def identity_readers(env: Mapping[str, str] | None = None) -> dict[str, IdentityReader]:
    """``TSW_HOST`` values and who reads each call's session for them (DN049 §3.3)."""
    result: dict[str, IdentityReader] = {}
    for registration in registrations(env):
        for value, reader in registration.call_identities.items():
            result.setdefault(value, reader)
    return result


def host(name: str | None = None, env: Mapping[str, str] | None = None) -> HostIntegration:
    """The host integration ``name`` (the default host when None)."""
    hosts = host_integrations(env)
    chosen = name or DEFAULT_HOST
    try:
        return hosts[chosen]
    except KeyError:
        raise rejected(
            f"没有宿主集成 {chosen}（本版本有：{', '.join(sorted(hosts))}）",
            reason="unknown_host",
            host=chosen,
        ) from None


def configured_host(config: Any, env: Mapping[str, str] | None = None) -> HostIntegration:
    """The host integration of a data directory's configuration (``plugins.host_integration``);
    the default when the configuration cannot say (an invalid one keeps its host's rendering)."""
    try:
        name = config.get("plugins.host_integration")
    except Exception:  # an unreadable configuration
        name = None
    hosts = host_integrations(env)
    return hosts.get(str(name or DEFAULT_HOST)) or hosts[DEFAULT_HOST]


def adapter(name: str, env: Mapping[str, str] | None = None) -> SessionAdapter | None:
    return session_adapters(env).get(name)


def names(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(items))
