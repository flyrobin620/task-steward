"""Claude Code's hooks (CC012 §2): its hook input as neutral events, and the rules' decisions in
its output format (DN049 §3.4).

Claude Code names the session of a hook in the process environment
(``CLAUDE_CODE_HOST_SESSION_ID``), not in the hook input, so events carry no session ID and the
core reads the environment, as before. A deny is ``hookSpecificOutput.permissionDecision``, added
context ``hookSpecificOutput.additionalContext``, a Stop that continues the turn
``{"decision": "block"}``; allowing prints nothing.

:class:`Guard` is the rules on one Claude Code hook input, giving Claude Code's output as a
dictionary (None to allow): what ``tsw guard <Event>`` prints for this host, without the error
handling of the command's entry (:func:`tsw.host.guard.run`).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from tsw.guard import rules
from tsw.guard.actions import Decision, HookEvent, HookKind, HookOutput, ToolCall
from tsw.home import Home
from tsw.hosts.claude_code import HOST, VOCABULARY
from tsw.ledger import Ledger

EVENTS = ("SessionStart", "PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop")
KINDS: dict[str, HookKind] = {
    "SessionStart": "session_start",
    "PreToolUse": "pre_tool",
    "PostToolUse": "post_tool",
    "UserPromptSubmit": "prompt",
    "Stop": "stop",
}
WRITE_TOOLS = {
    "Edit": "file_path",
    "Write": "file_path",
    "MultiEdit": "file_path",
    "NotebookEdit": "notebook_path",
}
START_SESSION = "mcp__ccd_session__start_session"
# The host's session-scheduling tools.
SCHEDULERS = ("CronCreate", "ScheduleWakeup")
PATH_FIELDS = ("file_path", "path", "notebook_path")


def tool_call(name: str, tool_input: Mapping[str, Any]) -> ToolCall:
    """A Claude Code tool call in neutral terms."""
    paths = tuple(
        value for field in PATH_FIELDS if isinstance(value := tool_input.get(field), str) and value
    )
    pattern = tool_input.get("pattern") if name == "Glob" else None
    common: dict[str, Any] = {
        "tool": name,
        "paths": paths,
        "pattern": pattern if isinstance(pattern, str) else None,
        "arguments": tool_input,
    }
    if name in WRITE_TOOLS:
        return ToolCall(kind="write", target=str(tool_input.get(WRITE_TOOLS[name]) or ""), **common)
    if name in ("Bash", "PowerShell"):
        return ToolCall(
            kind="run",
            command=str(tool_input.get("command") or ""),
            shell=name.lower(),
            # Only Bash commands are read word by word (CC008 §5); PowerShell's are not.
            check_command=name == "Bash",
            **common,
        )
    if name == START_SESSION:
        return ToolCall(
            kind="start_session",
            name=str(tool_input.get("name") or ""),
            cwd=str(tool_input.get("cwd") or ""),
            **common,
        )
    if name in SCHEDULERS:
        return ToolCall(kind="timer", prompt=str(tool_input.get("prompt") or ""), **common)
    if name.startswith("mcp__"):
        server, _, rest = name[len("mcp__") :].partition("__")
        return ToolCall(kind="mcp", server=server, mcp_tool=rest, **common)
    return ToolCall(kind="other", **common)


class ClaudeHookCodec:
    """Claude Code's hook input and output."""

    def events(self) -> frozenset[str]:
        return frozenset(EVENTS)

    def decode(self, event: str, payload: Mapping[str, Any]) -> HookEvent:
        name = str(payload.get("tool_name") or "")
        raw_input: Any = payload.get("tool_input")
        tool_input: Mapping[str, Any] = (
            cast("Mapping[str, Any]", raw_input) if isinstance(raw_input, dict) else {}
        )
        kind = KINDS.get(event, "other")
        prompt_id = payload.get("prompt_id")
        transcript = payload.get("transcript_path")
        return HookEvent(
            kind=kind,
            name=event,
            cwd=Path(str(payload.get("cwd") or ".")),
            tool=tool_call(name, tool_input) if kind in ("pre_tool", "post_tool") else None,
            tool_response=payload.get("tool_response"),
            prompt=str(payload.get("prompt") or ""),
            prompt_id=prompt_id if isinstance(prompt_id, str) and prompt_id else None,
            transcript=transcript if isinstance(transcript, str) else None,
            stop_again=bool(payload.get("stop_hook_active")),
            source=str(payload.get("source") or ""),
            raw=payload,
        )

    def encode(self, event: HookEvent, decision: Decision | None) -> HookOutput:
        output = to_dict(event.name, decision)
        return HookOutput("" if output is None else json.dumps(output, ensure_ascii=False))

    def allow(self, event: str) -> HookOutput:
        del event
        return HookOutput("")

    def local(
        self, event: str, payload: Mapping[str, Any], home: Home, env: Mapping[str, str]
    ) -> HookOutput | None:
        del event, payload, home, env
        return None


def to_dict(event: str, decision: Decision | None) -> dict[str, Any] | None:
    """A decision as Claude Code's hook output; None prints nothing (allow)."""
    if decision is None or decision.kind == "allow":
        return None
    if decision.kind == "deny":
        return {
            "hookSpecificOutput": {
                "hookEventName": event,
                "permissionDecision": "deny",
                "permissionDecisionReason": decision.text,
            }
        }
    if decision.kind == "block":
        return {"decision": "block", "reason": decision.text}
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": decision.text}}


CODEC = ClaudeHookCodec()


class Guard:
    """The rules on one Claude Code hook input (``tsw guard <Event>`` for this host)."""

    def __init__(self, home: Home, env: Mapping[str, str], payload: Mapping[str, Any]) -> None:
        self.home = home
        self.env = env
        self.payload = payload
        self.rules = rules.Rules(home, env, HOST)

    # The rules' machine and ledger; tests set them to the harness's (a fixed clock).
    @property
    def machine(self) -> str:
        return self.rules.machine

    @machine.setter
    def machine(self, value: str) -> None:
        self.rules.machine = value

    @property
    def ledger(self) -> Ledger:
        return self.rules.ledger

    @ledger.setter
    def ledger(self, value: Ledger) -> None:
        self.rules.ledger = value

    def run(self, event: str) -> dict[str, Any] | None:
        hook = CODEC.decode(event, self.payload)
        return to_dict(event, self.rules.run(hook))


def touches_secret(tool: str, tool_input: Mapping[str, Any]) -> bool:
    """CC008 CC-B12 on a Claude Code tool call (:func:`tsw.guard.rules.touches_secret`)."""
    return rules.touches_secret(tool_call(tool, tool_input))


# The warning for a turn workdeck may have begun, in Claude Code's words (CC018 §1).
WORKDECK_TURN = rules.workdeck_turn(VOCABULARY)
