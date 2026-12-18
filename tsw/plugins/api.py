"""The host plugin interface (DN049 §3.1, DN006 §5, DN012 §2, DN013 §2).

A host plugin is a package under ``tsw/hosts/<host>/`` whose ``register()`` returns a
:class:`Registration`: the host integration it provides and the session adapters it declares.
The core reads capabilities and calls these interfaces; it never branches on a host's name
(DN006 §5.2). ``tsw/plugins/registry.py`` lists the plugins this version ships.

The hook layer is split three ways (DN049 §3.4): a host's :class:`HookCodec` turns its hook
input into a neutral :class:`HookEvent` (tool calls as :class:`ToolCall`), the core's rules
decide on neutral events and return a :class:`Decision`, and the codec writes the decision in
the host's output format. A failure anywhere in between allows the action: the core's entry
catches it and asks the codec for the host's "allow" (DN008 §8 rule 2).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from tsw.guard.actions import Decision, HookEvent, HookOutput

if TYPE_CHECKING:
    from tsw.home import Home
    from tsw.plugins.catalog import SessionCaps

# The interface version (DN006 §5.2): an incompatible change adds one; the core refuses a
# plugin built for another version.
PLUGIN_API = 1


@dataclass(frozen=True)
class HostCaps:
    """What a host integration can do (DN012 §3; DN049 §3.9)."""

    name: str
    enforcement: Literal["enforced", "advisory"]
    covers: tuple[str, ...]
    # The Dashboard can put a message into a running session of this host (DN025, DN026);
    # without it answers and new tasks go to the main session's inbox (DN049 §3.9).
    dashboard_delivery: bool = False
    # The host application's closing can trigger the self-update (DN033).
    update_on_app_close: bool = False
    # The host wraps the prompt a timer sends in a marker of its own (Copilot's
    # ``<session_automation>``), so a scheduled prompt needs no ``<scheduled-task>`` tag; a
    # worker may then set no timer at all (CC-B8, DN049 §8).
    timer_marked: bool = False
    # The host opens Markdown relative links from a session-scoped ``files/`` directory
    # (Copilot's ``~/.copilot/session-state/<session_id>/files/``, CP029 §2, DN049 §10).
    session_files: bool = False
    # The host supports reloading the session's MCP server in place without restarting the app
    # (Copilot's ``/mcp reload``, CP030 §2, DN049 §11).
    mcp_reload: bool = False
    # The main session can offer options without waiting for a native form (CP016 §6.1).
    message_questions: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "enforcement": self.enforcement, "covers": list(self.covers)}


IdentityReader = Callable[[Mapping[str, str], object], "CallIdentity | None"]


@dataclass(frozen=True)
class CallIdentity:
    """The session a host names for one call (an MCP ``tools/call`` or a hook), DN049 §3.3."""

    session_id: str
    cwd: Path | None = None


# ---------------------------------------------------------------------- hooks


class HookCodec(Protocol):
    """A host's hook input and output (DN049 §3.4)."""

    def events(self) -> frozenset[str]:
        """The host's hook event names this codec accepts."""
        ...

    def decode(self, event: str, payload: Mapping[str, Any]) -> HookEvent: ...

    def encode(self, event: HookEvent, decision: Decision | None) -> HookOutput: ...

    def allow(self, event: str) -> HookOutput:
        """The host's "allow" for ``event``: what a failing or skipped hook prints."""
        ...

    def local(
        self, event: str, payload: Mapping[str, Any], home: Home, env: Mapping[str, str]
    ) -> HookOutput | None:
        """A host-only event the codec answers itself (none for Claude Code). ``home`` and
        ``env`` are what the core's entry resolved, for a codec that goes back into that entry
        (Copilot's batched ``preToolUse``, DN049 §8)."""
        ...


# ---------------------------------------------------------------------- text


@dataclass(frozen=True)
class HostVocabulary:
    """The host's words in what the core tells the model (DN049 §3.6).

    ``words`` maps a neutral key (``send_message``, ``archive_session``, ``set_title``, …) to the
    host's tool name or phrase; :meth:`word` refuses an unknown key, so a host that lacks a word
    is found by the tests instead of producing a broken instruction.
    """

    words: Mapping[str, str]
    # Environment variables that mark a process as running inside a host session (tsw.direct).
    session_markers: tuple[str, ...] = ()

    def word(self, key: str) -> str:
        try:
            return self.words[key]
        except KeyError:
            raise KeyError(f"宿主词表缺少 {key}") from None

    def fill(self, template: str) -> str:
        """``template`` with ``{key}`` placeholders replaced from the words."""
        return template.format_map(_Words(self))


class _Words(dict[str, str]):
    def __init__(self, vocabulary: HostVocabulary) -> None:
        super().__init__()
        self._vocabulary = vocabulary

    def __missing__(self, key: str) -> str:
        return self._vocabulary.word(key)


@dataclass(frozen=True)
class TurnOrigin:
    """Where the messages of a session's current turn came from (CC018 §1), as a host reads it.

    ``origins``: one entry per message, ``user`` / ``peer`` / ``scheduled`` / ``unknown``;
    ``via`` names how a ``peer`` message arrived when the host can tell (``workdeck``, …).
    """

    origins: tuple[str, ...]
    via: str | None = None


# ---------------------------------------------------------------------- interfaces


class TurnReader(Protocol):
    """Where the messages of a session's turn came from, as the host records them (CC018 §1).

    ``origin`` values are the host's own; the core only asks :meth:`typed_by_user` and
    :meth:`via` about them.
    """

    def prompt_origin(self, transcript: Any, prompt_id: Any) -> dict[str, Any] | None: ...

    def turn_origins(
        self, transcript: Any, turn_id: Any, prompts: Sequence[str]
    ) -> list[dict[str, Any] | None]: ...

    def typed_by_user(self, origin: dict[str, Any] | None) -> bool | None: ...

    def via(self, origin: dict[str, Any] | None) -> str | None: ...


class SessionInbox(Protocol):
    """Putting a message into a running session of the host (DN025, DN026, DN038)."""

    SENDER: str  # the sender name the Dashboard's messages carry
    MAX_CHARS: int

    def sessions_dir(self) -> Path: ...

    def targets(self, host_session_id: str, directory: Path | None = None) -> list[Any]: ...

    def deliver(self, host_session_id: str, text: str, directory: Path | None = None) -> Any: ...


@dataclass(frozen=True)
class AppProcess:
    """The host application whose closing triggers the self-update (DN033)."""

    image: str  # the process image name, as the OS lists it
    label: str  # how the user calls it
    # Whether a process with that image is the application's main process (not a helper).
    is_main: Callable[[Any], bool]


@runtime_checkable
class HostIntegration(Protocol):
    """A host integration (DN012 §2) with the additions of DN049 §3.2–§3.9."""

    name: str

    def capabilities(self) -> HostCaps: ...

    def render_instructions(self, home: Home) -> list[Path]:
        """Write the main session's instructions, the skills and the worker instructions."""
        ...

    def render_sources(self) -> frozenset[str]:
        """Product files whose change needs ``tsw host render`` (DN030 §1)."""
        ...

    def text_slots(self) -> Mapping[str, str] | None:
        """The host's text for each named slot (DN049 §3.5); None: the sources' own text."""
        ...

    def vocabulary(self) -> HostVocabulary: ...

    def hook_codec(self) -> HookCodec: ...

    def call_identity(self, env: Mapping[str, str], meta: object) -> CallIdentity | None: ...

    def install_hint(self, home: Home) -> str: ...

    def update_plugin(self, env: Mapping[str, str]) -> dict[str, Any]:
        """Bring the host's copy of tsw's plugin up to date (``tsw host render``, DN030)."""
        ...

    def render_restart(self) -> str:
        """What ``tsw host render`` says last: how running sessions pick the result up."""
        ...

    def installed_copies(self, env: Mapping[str, str]) -> list[dict[str, Any]]:
        """The host's installed copies of tsw's plugin and whether each is current."""
        ...

    def setup_steps(self) -> Any:
        """The host's part of ``tsw setup`` (DN009): plugin install, user settings, removal."""
        ...

    def auto_mode_rules(self) -> tuple[str, ...]:
        """Standing permission rules the user's settings need (empty when the host has none)."""
        ...

    def session_notice(self, env: Mapping[str, str]) -> str | None:
        """A note for a session at its start, e.g. that it runs an outdated plugin copy."""
        ...

    def turns(self) -> TurnReader: ...

    def session_inbox(self) -> SessionInbox | None:
        """Delivery into running sessions; None without ``dashboard_delivery``."""
        ...

    def app_process(self) -> AppProcess | None:
        """The host application (DN033); None without ``update_on_app_close``."""
        ...

    def owned_file(self, home: Home, path: Path) -> str | None:
        """Why no session may write ``path`` (a file the host's render generates at the data
        directory's root, CC-B2), or None."""
        ...

    def memory_file(self, path: Path) -> str | None:
        """Why a worker may not write ``path`` (the host's memory), or None. No longer called by
        the core (decision 0008: tsw guards only its own data); kept so plugins written for it
        still load."""
        ...

    def default_config(self) -> Mapping[str, Any]:
        """Configuration a new data directory of this host starts with, over the core's defaults
        (``tsw init --host``, DN049 §3.7): its session adapters for the roles, and capability
        settings it needs (empty for the default host, whose values are the defaults)."""
        ...

    def skills_dir(self, home: Home) -> Path:
        """Where the host's render puts the data directory's skills (a worker's brief lists
        them, DN049 §3.5)."""
        ...

    def clear_worker_settings(self, workdir: Path) -> bool:
        """Remove settings an earlier tsw wrote into a worker's execution directory."""
        ...

    def session_files_dir(self, session_id: str | None, env: Mapping[str, str]) -> Path | None:
        """This session's own ``files/`` directory when ``capabilities().session_files`` is true,
        else None (CP029 §2, DN049 §10)."""
        ...


@runtime_checkable
class SessionAdapter(Protocol):
    """A session adapter (DN013 §2): its capabilities, and for delegated adapters the checks of
    what the main session hands back."""

    name: str

    def capabilities(self) -> SessionCaps: ...

    def session_href(self, session_ref: str) -> str | None:
        """The host's address of a session, for links (DN049 §3.9); None when it has none."""
        ...

    def check_worktree(self, worktree: Mapping[str, Any]) -> list[str]:
        """Problems with a receipt's ``worktree`` (DN049 §3.2), in the host's terms."""
        ...


@dataclass(frozen=True)
class Registration:
    """What a plugin provides (DN006 §5.1)."""

    name: str
    plugin_api: int
    host_integrations: Mapping[str, HostIntegration] = field(
        default_factory=dict[str, "HostIntegration"]
    )
    sessions: Mapping[str, SessionAdapter] = field(default_factory=dict[str, "SessionAdapter"])
    # Neutral permission modes (DN003 §3.1) as this plugin's host names them (CC013).
    permission_names: Mapping[str, Mapping[str, str]] = field(
        default_factory=dict[str, "Mapping[str, str]"]
    )
    # ``TSW_HOST`` values (the MCP registration's) and who resolves each call's session from
    # them (DN049 §3.3): a host integration's ``call_identity``, or a reader of its own for a
    # host this version has no integration for (Codex, T369).
    call_identities: Mapping[str, IdentityReader] = field(
        default_factory=dict[str, "IdentityReader"]
    )
