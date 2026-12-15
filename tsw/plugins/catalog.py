"""Capability declarations of the plugin implementations this version ships (DN013 §3, DN014 §2).

Configuration validation (DN003 §4 rule 4 and 8) decides from these declarations, never from a
host name. The session adapters, host integrations and permission names come from the plugins
registered in :mod:`tsw.plugins.registry` (DN049 §3.1), read on first use: a plugin's package
imports :class:`SessionCaps` from here. Implementations not registered are not available in this
version.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, TypeVar, overload

V = TypeVar("V")


@dataclass(frozen=True)
class SessionCaps:
    host: str
    execution: Literal["direct", "delegated"]
    interactive: bool
    oneshot: bool
    read_only_enforced: bool
    incremental: bool
    user_direct_chat: bool
    wake: Literal["push", "poll", "none"]
    dispatch_window: bool
    prestart: bool
    reuse_session: bool
    open_existing_dir: bool
    timer: bool = False  # the host wakes the session on a schedule (DN019)
    timer_days: int | None = None  # how long the host keeps a recurring timer, if limited
    # The host tells the session that started another one whenever that one ends a turn, and
    # can undo the link: the orchestrator detaches the routine session (DN019 §8).
    detach: bool = False
    # tsw can archive the one-shot threads it started, when the worker submits (DN042).
    oneshot_archive: bool = False
    # DN049 §3.2: the host makes a worktree for the session and can read back its path and
    # branch (tsw then registers it instead of making one; needs ``open_existing_dir`` false).
    host_worktree: bool = False
    # Archiving or closing the session deletes its worktree (DN049 §3.2 item 7).
    close_deletes_dir: bool = False
    # The session can move itself into another folder: the spare pool's premise (DN038).
    move_into_dir: bool = False
    # A message the host accepted reaches the session even when the host restarts; without it
    # tsw keeps every delivery until the session confirms it (DN049 §3.9).
    durable_delivery: bool = True
    # The main session can rename another session; without it a session renames only itself,
    # and the main session asks it to (DN037, DN049 §8).
    rename_peer: bool = True
    # The session can clear its own context; without it the routine session is replaced by a
    # new generation when its context is due for clearing (DN019 §7, DN049 §8).
    clear_context: bool = True
    # Host-specific options recorded with a delegated session start, without the prompt (CP013).
    launch_options: Callable[[str, str], dict[str, str]] | None = None


@dataclass(frozen=True)
class ChannelCaps:
    request_response: bool
    notify: bool
    collect: Literal["push", "poll", "none"]
    execution: Literal["direct", "delegated"]


CHANNELS: dict[str, ChannelCaps] = {
    "in-session": ChannelCaps(
        request_response=True, notify=False, collect="push", execution="direct"
    ),
    # Cards go out from the orchestrator; replies come back through the routine board
    # (DN014 §3). No notify in this version.
    "teams-chat": ChannelCaps(
        request_response=True, notify=False, collect="poll", execution="delegated"
    ),
}

STORAGE_BACKENDS = ("fs",)


def _registry() -> Any:
    """:mod:`tsw.plugins.registry`, imported on first use: plugins import this module."""
    import importlib  # noqa: PLC0415

    return importlib.import_module("tsw.plugins.registry")


class _Lazy(MutableMapping[str, V]):
    """A mapping computed on first use and again when the registered plugins change
    (``TSW_PLUGINS``); tests may patch entries, as they did the dict."""

    def __init__(self, make: Callable[[], Mapping[str, V]]) -> None:
        self._make = make
        self._value: dict[str, V] | None = None
        self._key: Any = None

    def _get(self) -> dict[str, V]:
        key = _registry().loaded_key()
        if self._value is None or key != self._key:
            self._value, self._key = dict(self._make()), key
        return self._value

    def __setitem__(self, key: str, value: V) -> None:
        self._get()[key] = value

    def __delitem__(self, key: str) -> None:
        del self._get()[key]

    def __getitem__(self, key: str) -> V:
        return self._get()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._get())

    def __len__(self) -> int:
        return len(self._get())

    def __repr__(self) -> str:
        return repr(self._get())


class _LazyNames(Sequence[str]):
    """A tuple of names computed on first use."""

    def __init__(self, make: Callable[[], tuple[str, ...]]) -> None:
        self._make = make
        self._value: tuple[str, ...] | None = None
        self._key: Any = None

    def _get(self) -> tuple[str, ...]:
        key = _registry().loaded_key()
        if self._value is None or key != self._key:
            self._value, self._key = self._make(), key
        return self._value

    @overload
    def __getitem__(self, index: int) -> str: ...
    @overload
    def __getitem__(self, index: slice) -> Sequence[str]: ...
    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            return self._get()[index]
        return self._get()[int(index)]

    def __len__(self) -> int:
        return len(self._get())

    def __repr__(self) -> str:
        return repr(self._get())


# Read from the registered plugins (DN049 §3.1): the configuration's checks and the core read
# these tables, never a host's name.
SESSIONS: Mapping[str, SessionCaps] = _Lazy(
    lambda: {name: a.capabilities() for name, a in _registry().session_adapters().items()}
)
HOST_INTEGRATIONS: Sequence[str] = _LazyNames(lambda: tuple(_registry().host_integrations()))
# Neutral permission modes (DN003 §3.1) as each host names them (CC013).
PERMISSION_NAMES: Mapping[str, dict[str, str]] = _Lazy(lambda: _registry().permission_names())
