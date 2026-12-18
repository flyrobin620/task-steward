"""Neutral hook events, tool calls and decisions (DN049 §3.4).

A host's hook codec (:class:`tsw.plugins.api.HookCodec`) turns its hook input into a
:class:`HookEvent` whose tool call is a :class:`ToolCall`; the rules (:mod:`tsw.guard.rules`)
decide on these alone and return a :class:`Decision`, which the codec writes in the host's
format. Nothing here knows a host's tool or event names.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

ToolKind = Literal[
    "write",
    "run",
    "read",
    "start_session",
    "timer",
    "mcp",
    "ask_user",
    "answer_peer_input",
    "create_pr",
    "other",
]
AskOutcome = Literal["accept", "decline", "cancel", "other"]


@dataclass(frozen=True)
class ToolCall:
    """A tool call as the guard rules see it (DN049 §3.4), whatever the host calls the tool.

    ``write``: ``target`` is the file written; ``run``: a shell ``command`` (no rule reads it,
    DN008 §10: hosts no longer hook their shells); ``read``: ``paths`` read (``pattern`` for a
    file search); ``start_session``: ``name`` and ``cwd`` of the session to create, or the host
    ``project`` it opens in for a host that starts sessions in projects (DN049 §8); ``timer``: the
    scheduled ``prompt``; ``mcp``: ``server`` and ``mcp_tool``; ``ask_user``: the host's native
    interactive question box (``ask_outcome`` and ``ask_text`` on post-tool, DN049 §9);
    ``answer_peer_input``: answering another session's open question box (refused by CC-B13);
    ``create_pr``: the host's built-in pull request tool (CC-B14); ``other``: anything else.
    ``tool`` is the host's own name, kept for messages and for host-specific checks such as the
    routine session's fetch tools.
    """

    kind: ToolKind
    tool: str
    target: str | None = None  # ``write``: the file written
    # ``write``: further files the same call writes (a patch that changes several files); the
    # write rules check each of them like ``target`` (DN049 §3.4).
    targets: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()  # every path the call names
    pattern: str | None = None
    command: str | None = None
    shell: str | None = None
    # Deprecated and ignored by the core since decision 0008 (no rule reads shell commands); kept
    # in its place so a plugin_api 1 codec that passes it, by keyword or by position, still
    # builds its calls (DN049 §7, compatibility.md).
    check_command: bool = False
    name: str | None = None
    cwd: str | None = None
    project: str | None = None  # ``start_session``: the host project (``control.host_project``)
    prompt: str | None = None
    server: str | None = None
    mcp_tool: str | None = None
    ask_outcome: AskOutcome | None = None
    ask_text: str | None = None
    tool_call_id: str | None = None
    arguments: Mapping[str, Any] = field(default_factory=dict[str, Any])

    @property
    def writes(self) -> bool:
        """A hooked host control call a session that may not act yet (pending, revoked, an
        unclaimed spare) is refused: creating a session or setting a timer (CC008 CC-B10),
        opening a pull request (CP008 CC-B14). File edits are checked by path alone (CC-B1,
        CC-B2) and shell commands are not hooked (DN008 §10)."""
        return self.kind in ("start_session", "timer", "create_pr")


HookKind = Literal["session_start", "prompt", "pre_tool", "post_tool", "stop", "other"]


@dataclass(frozen=True)
class HookEvent:
    """One hook call in neutral terms."""

    kind: HookKind
    name: str  # the host's event name, as the host's output must repeat it
    cwd: Path
    session_id: str | None = None  # from the hook input; None: the process environment's
    tool: ToolCall | None = None
    tool_response: Any = None
    prompt: str | None = None
    prompt_id: str | None = None
    transcript: str | None = None
    stop_again: bool = False  # the session is stopping again after a Stop that blocked
    # How a session started (``startup``, ``resume``; ``compact``, ``clear`` after its context
    # was compacted or cleared, DN012 §2, T409), when the host says.
    source: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict[str, Any])


@dataclass(frozen=True)
class Decision:
    """What the rules decided: allow, deny with a reason, or add context for the model."""

    kind: Literal["allow", "deny", "context", "block"]
    text: str = ""

    @staticmethod
    def allow() -> Decision:
        return Decision("allow")


@dataclass(frozen=True)
class HookOutput:
    stdout: str
    exit_code: int = 0
