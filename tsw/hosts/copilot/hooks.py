"""The Copilot app's hooks (CP012 §2, CP008): its hook input as neutral events, and the rules'
decisions in its output format (DN049 §3.4).

Input: camelCase fields; the session is the input's ``sessionId`` (the hook process's
environment names another one, CP012 §2.2) and its directory the input's ``cwd`` (with the
``\\\\?\\`` prefix removed). ``preToolUse`` comes one call at a time (``toolName``,
``toolArgs``) or as a batch (``toolCalls``, CP008 §3): a batch is decided call by call and denied
as a whole when any call is.

Output: always a JSON object, ``{}`` to allow (the app's hooks are fail-closed, so the core's
entry falls back to it on any error). A deny is ``permissionDecision``; context for the model is
``additionalContext``; an ``agentStop`` that continues the turn is ``{"decision": "block"}``.

``preMcpToolCall`` (no Claude Code counterpart) is answered here (:meth:`CopilotHookCodec.local`):
for tsw's own MCP server it puts the calling session and directory into the call's ``_meta``
(``metaToUse``), which :func:`tsw.hosts.copilot.call_identity` reads.

Messages the app injects into a session carry the app's own wrappers (CP013 "消息来源的识别"):
``<cross_session_message>``, ``<system_notification>``, ``<session_automation>``. The core knows
injected messages by the wrappers it lists (:data:`tsw.machine.ask_user.AUTOMATED_PREFIXES`), so
the codec names the app's wrapper with the core's equivalent at the start of the prompt (the
rest is unchanged): never the user's words, whatever the app calls it. The app wraps the user's
first message of a session in ``<user_message>`` after a naming instruction: the codec hands the
core the words inside.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from tsw.guard.actions import AskOutcome, Decision, HookEvent, HookKind, HookOutput, ToolCall
from tsw.home import Home
from tsw.hosts.copilot import MCP_SERVER, META_CWD, META_SESSION, strip_long_path

EVENTS = ("sessionStart", "userPromptSubmitted", "preToolUse", "postToolUse", "agentStop")
LOCAL_EVENTS = ("preMcpToolCall",)
KINDS: dict[str, HookKind] = {
    "sessionStart": "session_start",
    "userPromptSubmitted": "prompt",
    "preToolUse": "pre_tool",
    "postToolUse": "post_tool",
    "agentStop": "stop",
}
# The app's tools (CP008 §3) as neutral kinds.
WRITE_TOOLS = ("create", "edit", "str_replace_editor", "write")
PATCH_TOOL = "apply_patch"
SHELL_TOOLS = ("powershell", "bash", "shell")
READ_TOOLS = ("view", "grep", "glob", "rg")
START_SESSION = "create_session"
SCHEDULER = "save_session_automation"
ASK_USER_TOOL = "ask_user"
ANSWER_PEER_INPUT_TOOL = "answer_session_input"
CREATE_PR_TOOL = "create_pull_request"
# Observed textResultForLlm prefixes from Copilot 1.0.124 ask_user (CP016 §2).
_ASK_ACCEPT_PREFIXES = ("User responded: ", "User selected: ")
_ASK_DECLINE_PREFIX = "The user is not available to respond"
_ASK_CANCEL_TEXTS = ("User cancelled the request.", "User skipped question")
PATH_FIELDS = ("path", "file_path", "filePath")
# The app's wrappers of injected messages, and the core's name for the same kind of message.
WRAPPERS = (
    ("<cross_session_message", "<cross-session-message"),
    ("<system_notification", "<task-notification"),
    ("<session_automation", "<scheduled-task"),
)
# What the app sends a session in autopilot when a turn ends before ``task_complete``: its
# continuation, never the user's words (found by the live copilot-e2e run, T406).
AUTOPILOT_CONTINUATIONS = ("You have not yet marked the task as complete",)
_FIRST_MESSAGE = re.compile(r"<user_message>\n?(.*?)\n?</user_message>", re.DOTALL)
_PATCH_PATHS = re.compile(
    r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\s*$", re.MULTILINE
)


def _mapping(value: object) -> Mapping[str, Any]:
    return cast("Mapping[str, Any]", value) if isinstance(value, dict) else {}


def _args(value: object) -> Mapping[str, Any]:
    """Tool arguments: an object, or the JSON text of one."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return _mapping(value)


def patch_paths(patch: str, cwd: str | None) -> list[str]:
    """The files an ``apply_patch`` body writes (CP008 §3): every ``*** Add File:``,
    ``*** Update File:``, ``*** Delete File:`` and ``*** Move to:`` path, relative ones under the
    session's directory."""
    found: list[str] = []
    for match in _PATCH_PATHS.finditer(patch):
        raw = strip_long_path(match.group(1).strip().strip('"'))
        path = Path(raw)
        if not path.is_absolute() and cwd:
            path = Path(cwd) / path
        text = str(path)
        if text not in found:
            found.append(text)
    return found


SUCCESSOR_PREFIX = "tsw-main-"  # the successor main session's name (tsw-update skill)


def is_successor(args: Mapping[str, Any]) -> bool:
    """A ``create_session`` that starts the main session's successor in the creator's folder."""
    return not args.get("workspace_type") and str(args.get("name") or "").startswith(
        SUCCESSOR_PREFIX
    )


def parse_ask_user_result(tool_result: object) -> tuple[AskOutcome, str | None]:
    """Classify a Copilot ``ask_user`` postToolUse ``toolResult`` (CP016 §2–§3).

    Command hooks receive ``{resultType, textResultForLlm}`` (SDK callbacks may also carry
    ``toolTelemetry.properties.elicitation_action``). Only ``resultType == "success"`` with a
    non-empty ``User responded: `` or ``User selected: `` payload (and no non-accept telemetry
    action) counts as ``accept``.
    """
    if not isinstance(tool_result, Mapping):
        return "other", None
    result = cast("Mapping[str, Any]", tool_result)
    if result.get("resultType") != "success":
        return "other", None
    telemetry = _mapping(result.get("toolTelemetry"))
    props = _mapping(telemetry.get("properties"))
    action = props.get("elicitation_action")
    if isinstance(action, str) and action:
        if action == "decline":
            return "decline", None
        if action == "cancel":
            return "cancel", None
        if action != "accept":
            return "other", None
    text = result.get("textResultForLlm")
    if not isinstance(text, str):
        return "other", None
    if text.startswith(_ASK_DECLINE_PREFIX):
        return "decline", None
    stripped = text.strip()
    if stripped in _ASK_CANCEL_TEXTS:
        return "cancel", None
    for prefix in _ASK_ACCEPT_PREFIXES:
        if text.startswith(prefix):
            body = text[len(prefix) :].strip()
            return ("accept", body) if body else ("other", None)
    return "other", None


def tool_call(
    name: str,
    args: Mapping[str, Any],
    cwd: str | None = None,
    *,
    tool_result: object = None,
    tool_call_id: str | None = None,
) -> ToolCall:
    """An app tool call in neutral terms (CP008 §3)."""
    paths = tuple(
        strip_long_path(value)
        for field in PATH_FIELDS
        if isinstance(value := args.get(field), str) and value
    )
    common: dict[str, Any] = {"tool": name, "arguments": args}
    if tool_call_id:
        common["tool_call_id"] = tool_call_id
    if name == ASK_USER_TOOL:
        if tool_result is not None:
            outcome, answer = parse_ask_user_result(tool_result)
            return ToolCall(
                kind="ask_user", ask_outcome=outcome, ask_text=answer, paths=paths, **common
            )
        return ToolCall(kind="ask_user", paths=paths, **common)
    if name == ANSWER_PEER_INPUT_TOOL:
        return ToolCall(kind="answer_peer_input", paths=paths, **common)
    if name == CREATE_PR_TOOL:
        return ToolCall(kind="create_pr", paths=paths, **common)
    if name in WRITE_TOOLS:
        target = paths[0] if paths else ""
        return ToolCall(kind="write", target=target, paths=paths, **common)
    if name == PATCH_TOOL:
        body = args.get("input") or args.get("patch") or args.get("content") or ""
        files = patch_paths(str(body), cwd)
        if not files:
            return ToolCall(kind="other", paths=paths, **common)
        return ToolCall(
            kind="write", target=files[0], targets=tuple(files[1:]), paths=tuple(files), **common
        )
    if name in SHELL_TOOLS:
        shell = "powershell" if name == "powershell" else "bash"
        return ToolCall(
            kind="run",
            command=str(args.get("command") or ""),
            shell=shell,
            # The app's only shell is PowerShell: its commands are read word by word like Claude
            # Code's Bash (CP008 §3; tsw.host.shell knows the cmdlets), else push, pull request
            # and merge would go unchecked on this host.
            check_command=True,
            paths=paths,
            **common,
        )
    if name in READ_TOOLS:
        pattern = args.get("pattern") if name in ("glob", "grep", "rg") else None
        return ToolCall(
            kind="read",
            paths=paths,
            pattern=pattern if isinstance(pattern, str) else None,
            **common,
        )
    if name == START_SESSION:
        return ToolCall(
            kind="start_session",
            name=str(args.get("name") or ""),
            # create_session has no directory: the project decides it (CP010 §2). The main
            # session's successor (``tsw-main-*``, no ``workspace_type``) names its project,
            # which CC-B9 allows only when it is the data directory's (``control.host_project``,
            # CP008 §5); every other session's name must be recorded first.
            cwd="" if is_successor(args) else str(args.get("project_id") or ""),
            project=str(args.get("project_id") or "") if is_successor(args) else None,
            **common,
        )
    if name == SCHEDULER:
        if args.get("clear") is True:
            return ToolCall(kind="other", **common)  # clearing schedules nothing
        return ToolCall(kind="timer", prompt=str(args.get("prompt") or ""), **common)
    server, dash, tool = name.partition("-")
    if dash and server and tool and server not in SHELL_TOOLS:
        return ToolCall(kind="mcp", server=server, mcp_tool=tool, paths=paths, **common)
    return ToolCall(kind="other", paths=paths, **common)


# Blocks the app adds around a message the user typed (the time, its own notices and reminders):
# the user's words are what is left (found by the live copilot-e2e run, T406).
_APP_BLOCKS = re.compile(
    r"\s*<(system_notification|system_reminder|current_datetime)>.*?</\1>\s*", re.DOTALL
)


# What the app appends after the user's words, each starting a line: its notices, reminders and
# the message's source reference (``<app_user_message_source_json>`` and the sentence that
# explains it). Everything from the first of them on is the app's.
_APP_TAIL = re.compile(
    r"\n\s*<(system_notification|system_reminder|app_user_message_source_json)>", re.DOTALL
)


def _without_app_blocks(text: str) -> str:
    """``text`` without the app's blocks before the user's words and what it appends after."""
    while True:
        lead = _APP_BLOCKS.match(text)
        if lead is None or lead.start() != 0:
            break
        text = text[lead.end() :]
    tail = _APP_TAIL.search(text)
    if tail is not None and text[: tail.start()].strip():
        text = text[: tail.start()].rstrip()
    return text


def user_prompt(prompt: str) -> str:
    """A prompt as the core reads it: the app's wrapper of an injected message named as the
    core names it, the user's first message without the app's naming instruction."""
    stripped = prompt.lstrip()
    for ours, core in WRAPPERS:
        if stripped.startswith(ours):
            return core + stripped[len(ours) :]
    if stripped.startswith(AUTOPILOT_CONTINUATIONS):
        return "<task-notification autopilot>\n" + stripped
    if stripped.startswith("Name this session"):
        first = _FIRST_MESSAGE.search(stripped)
        if first is not None:
            return _without_app_blocks(first.group(1))
    return _without_app_blocks(prompt)


def _cwd(payload: Mapping[str, Any]) -> str:
    return strip_long_path(str(payload.get("cwd") or "."))


class CopilotHookCodec:
    """The Copilot app's hook input and output."""

    def events(self) -> frozenset[str]:
        return frozenset((*EVENTS, *LOCAL_EVENTS))

    def decode(self, event: str, payload: Mapping[str, Any]) -> HookEvent:
        kind = KINDS.get(event, "other")
        cwd = _cwd(payload)
        call: ToolCall | None = None
        if kind in ("pre_tool", "post_tool"):
            name = str(payload.get("toolName") or "")
            raw_call_id = payload.get("toolCallId")
            call_id = raw_call_id if isinstance(raw_call_id, str) and raw_call_id else None
            if name:
                call = tool_call(
                    name,
                    _args(payload.get("toolArgs")),
                    cwd,
                    tool_result=payload.get("toolResult") if kind == "post_tool" else None,
                    tool_call_id=call_id,
                )
        if event == "sessionStart":
            prompt = str(payload.get("initialPrompt") or "")
        else:
            prompt = str(payload.get("prompt") or "")
        transcript = payload.get("transcriptPath")
        session = payload.get("sessionId")
        raw: Mapping[str, Any] = payload
        response: Any = payload.get("toolResult")
        if kind == "post_tool":
            # The core reads a call's arguments as ``tool_input`` (the routine session's fetch
            # cache, CP019 §4) and its result as text: the app gives ``toolArgs`` and
            # ``toolResult.textResultForLlm``.
            raw = {**payload, "tool_input": dict(_args(payload.get("toolArgs")))}
            if isinstance(response, dict) and isinstance(
                text := cast("dict[str, Any]", response).get("textResultForLlm"), str
            ):
                response = text
        return HookEvent(
            kind=kind,
            name=event,
            cwd=Path(cwd),
            session_id=session if isinstance(session, str) and session else None,
            tool=call,
            tool_response=response,
            prompt=user_prompt(prompt) if prompt else "",
            transcript=transcript if isinstance(transcript, str) else None,
            stop_again=bool(payload.get("stop_hook_active") or payload.get("stopHookActive")),
            source=str(payload.get("source") or ""),
            raw=raw,
        )

    def encode(self, event: HookEvent, decision: Decision | None) -> HookOutput:
        return HookOutput(json.dumps(to_dict(event.name, decision), ensure_ascii=False))

    def allow(self, event: str) -> HookOutput:
        del event
        return HookOutput("{}")

    def local(
        self, event: str, payload: Mapping[str, Any], home: Home, env: Mapping[str, str]
    ) -> HookOutput | None:
        if event == "preMcpToolCall":
            return HookOutput(json.dumps(meta_to_use(payload), ensure_ascii=False))
        if event == "preToolUse" and isinstance(payload.get("toolCalls"), list):
            return batch(payload, home, env)
        return None


def to_dict(event: str, decision: Decision | None) -> dict[str, Any]:
    """A decision as the app's hook output; ``{}`` allows."""
    if decision is None or decision.kind == "allow":
        return {}
    if decision.kind == "deny":
        return {"permissionDecision": "deny", "permissionDecisionReason": decision.text}
    if decision.kind == "block":
        return {"decision": "block", "reason": decision.text}
    del event
    return {"additionalContext": decision.text}


def meta_to_use(payload: Mapping[str, Any]) -> dict[str, Any]:
    """``preMcpToolCall``: name the calling session and directory in the ``_meta`` of a call to
    tsw's own server (CP012 §2.1); any other server's calls are left alone."""
    if payload.get("serverName") != MCP_SERVER:
        return {}
    session = payload.get("sessionId")
    if not isinstance(session, str) or not session:
        return {}
    meta: dict[str, Any] = dict(_mapping(payload.get("_meta")))
    meta[META_SESSION] = session
    meta[META_CWD] = _cwd(payload)
    return {"metaToUse": meta}


def batch(payload: Mapping[str, Any], home: Home, env: Mapping[str, str]) -> HookOutput:
    """A ``preToolUse`` batch (CP008 §3): each call through the core's hook entry as a call of
    its own, with the data directory and environment that entry resolved (DN049 §8); the first
    deny refuses the batch and names the call."""
    from tsw.host.guard import run_hook  # noqa: PLC0415

    calls = cast("Sequence[Any]", payload.get("toolCalls"))
    common = {k: v for k, v in payload.items() if k != "toolCalls"}
    for call in calls:
        item = _mapping(call)
        single = {
            **common,
            "toolName": item.get("name"),
            "toolArgs": item.get("args"),
            "toolCallId": item.get("id"),
        }
        out = run_hook("preToolUse", home, env, json.dumps(single), "copilot")
        try:
            answer = _mapping(json.loads(out.stdout or "{}"))
        except ValueError:
            continue
        if answer.get("permissionDecision") == "deny":
            reason = str(answer.get("permissionDecisionReason") or "")
            denied = {
                "permissionDecision": "deny",
                "permissionDecisionReason": f"{item.get('name')}（{item.get('id')}）：{reason}",
            }
            return HookOutput(json.dumps(denied, ensure_ascii=False))
    return HookOutput("{}")


CODEC = CopilotHookCodec()
