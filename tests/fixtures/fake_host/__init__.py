"""A fake host plugin: the stand-in for a second host the core's extension points are tested with
(DN049 §5.3, T405).

It is what a plugin like Copilot's provides, shaped after the Copilot app (CP001–CP013), with
none of its details: a delegated worker adapter ``fake-app`` that cannot open a directory tsw
chooses (``open_existing_dir`` false) but makes a worktree itself and reads it back
(``host_worktree``), deletes it when the session is archived (``close_deletes_dir``), cannot move a
session (``move_into_dir`` false) and may lose an accepted message (``durable_delivery`` false);
a host integration ``fake-host`` with its own words, a slot text for every slot of the shared
sources, a hook format (camelCase input, a JSON object as output, ``{}`` to allow), and the
calling session in each MCP call's ``_meta`` (``fake/sessionId``). Load it with
``TSW_PLUGINS=tests.fixtures.fake_host`` (``tsw.plugins.registry``).

``MISSING_SLOT``: when the environment names a slot, this host gives no text for it, to test that
a render refuses (DN049 §3.5).
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from tsw.guard.actions import Decision, HookEvent, HookKind, HookOutput, ToolCall
from tsw.home import Home
from tsw.host import render
from tsw.plugins.api import (
    PLUGIN_API,
    AppProcess,
    CallIdentity,
    HostCaps,
    HostVocabulary,
    Registration,
    SessionInbox,
    TurnReader,
)
from tsw.plugins.catalog import SessionCaps
from tsw.roles import render_roles

NAME = "fake-host"
ADAPTER = "fake-app"
MISSING_SLOT = "TSW_FAKE_MISSING_SLOT"
META_KEY = "fake/sessionId"
SESSION_ENV = "FAKE_SESSION_ID"
SOURCES = Path(__file__).resolve().parents[3] / "tsw" / "host"
WORKER_SOURCE = Path(__file__).resolve().parents[3] / "plugin" / "roles" / "worker.md"
SKILLS = {
    "tsw-orchestrate": "orchestrate_skill.md",
    "handle-input": "handle_input_skill.md",
    "task-intake": "task_intake_skill.md",
    "gh-account": "gh_account_skill.md",
    "teams-chat": "teams_chat_skill.md",
    "tsw-demo": "demo_skill.md",
}

WORDS = {
    "send_message": "fake_send",
    "archive_session": "fake_archive",
    "set_title": "fake_rename",
    "clear_session": "fake_clear",
    "change_directory": "fake_cd",
    "start_session": "fake_create_session",
    "set_title_short": "fake_rename",
    "archive_session_short": "fake_archive",
    "get_session": "fake_get",
    "get_session_short": "fake_get",
    "detach_session": "fake_detach",
    "detach_session_short": "fake_detach",
    "ask_box": "fake_ask",
    "timer_create": "fake_timer",
    "timer_delete": "fake_timer_delete",
    "teams_fetch": "fake_teams_fetch",
    "app": "Fake app",
    "app_session": "Fake 会话",
    "host_session_label": "Fake 会话",
    "plugin_label": "Fake 插件",
    "settings_label": "Fake 设置",
    "settings_reason": "Fake 的设置由 tsw 生成",
}
VOCABULARY = HostVocabulary(words=WORDS, session_markers=(SESSION_ENV,))

FAKE_APP = SessionCaps(
    host=NAME,
    execution="delegated",
    interactive=True,
    oneshot=False,
    read_only_enforced=False,
    incremental=False,
    user_direct_chat=True,
    wake="push",
    dispatch_window=False,
    prestart=True,
    reuse_session=True,
    open_existing_dir=False,
    timer=True,
    host_worktree=True,
    close_deletes_dir=True,
    move_into_dir=False,
    durable_delivery=False,
)

KINDS: dict[str, HookKind] = {
    "sessionStart": "session_start",
    "preToolUse": "pre_tool",
    "postToolUse": "post_tool",
    "userPromptSubmitted": "prompt",
    "agentStop": "stop",
}


def slot_texts() -> dict[str, str]:
    """A text for every slot of the shared sources, but the one ``MISSING_SLOT`` names."""
    names: list[str] = render.slot_names(WORKER_SOURCE.read_text(encoding="utf-8"))
    for source in SKILLS.values():
        names += render.slot_names((SOURCES / source).read_text(encoding="utf-8"))
    missing = os.environ.get(MISSING_SLOT)
    return {name: f"[fake {name}]\n" for name in names if name != missing}


class FakeCodec:
    """The fake host's hook format: camelCase input, JSON output, ``{}`` allows."""

    def events(self) -> frozenset[str]:
        return frozenset([*KINDS, "preMcpToolCall"])

    def decode(self, event: str, payload: Mapping[str, Any]) -> HookEvent:
        if payload.get("explode"):
            raise RuntimeError("the fake host's input could not be read")
        args: Any = payload.get("toolArgs")
        tool_args = cast("dict[str, Any]", args) if isinstance(args, dict) else {}
        name = str(payload.get("toolName") or "")
        return HookEvent(
            kind=KINDS.get(event, "other"),
            name=event,
            cwd=Path(str(payload.get("cwd") or ".")),
            session_id=str(payload["sessionId"]) if payload.get("sessionId") else None,
            tool=tool_call(name, tool_args) if name else None,
            prompt=str(payload.get("prompt") or ""),
            raw=payload,
        )

    def encode(self, event: HookEvent, decision: Decision | None) -> HookOutput:
        if decision is None or decision.kind == "allow":
            return self.allow(event.name)
        if decision.kind == "deny":
            body = {"permissionDecision": "deny", "permissionDecisionReason": decision.text}
            return HookOutput(json.dumps(body, ensure_ascii=False))
        return HookOutput(json.dumps({"additionalContext": decision.text}, ensure_ascii=False))

    def allow(self, event: str) -> HookOutput:
        del event
        return HookOutput("{}")

    def local(
        self, event: str, payload: Mapping[str, Any], home: Home, env: Mapping[str, str]
    ) -> HookOutput | None:
        del home, env
        if event != "preMcpToolCall":
            return None
        meta = {META_KEY: payload.get("sessionId")}
        return HookOutput(json.dumps({"metaToUse": meta}))


def tool_call(name: str, args: Mapping[str, Any]) -> ToolCall:
    paths = tuple(str(v) for k, v in args.items() if k == "path" and isinstance(v, str))
    if name == "write_file":
        return ToolCall(kind="write", tool=name, target=str(args.get("path") or ""), paths=paths)
    if name == "apply_patch":
        # One call that writes several files (the targets after the first).
        listed: Any = args.get("paths") or []
        files = [str(p) for p in cast("list[Any]", listed) if isinstance(p, str)]
        first, rest = (files[0], tuple(files[1:])) if files else ("", ())
        return ToolCall(kind="write", tool=name, target=first, targets=rest, paths=tuple(files))
    if name == "shell":
        command = str(args.get("command") or "")
        # Still asks for the command to be read, as a plugin_api 1 codec did: the core ignores it.
        return ToolCall(kind="run", tool=name, command=command, shell="bash", check_command=True)
    if name == "create_session":
        return ToolCall(
            kind="start_session",
            tool=name,
            name=str(args.get("name") or ""),
            cwd=str(args.get("cwd") or ""),
        )
    if name == "schedule":
        return ToolCall(kind="timer", tool=name, prompt=str(args.get("prompt") or ""))
    return ToolCall(kind="other", tool=name, paths=paths)


class NoTurns:
    """The fake host keeps no transcript a turn's origin could be read from."""

    def prompt_origin(self, transcript: Any, prompt_id: Any) -> dict[str, Any] | None:
        del transcript, prompt_id
        return None

    def turn_origins(self, transcript: Any, turn_id: Any, prompts: Any) -> list[Any]:
        del transcript, turn_id
        return [None for _ in prompts]

    def typed_by_user(self, origin: dict[str, Any] | None) -> bool | None:
        del origin
        return None

    def via(self, origin: dict[str, Any] | None) -> str | None:
        del origin
        return None


class FakeSetup:
    """The fake host's part of ``tsw setup``: nothing to install."""

    RULE_NAMES: tuple[str, ...] = ()

    def find_claude(self, env: Mapping[str, str], explicit: str | None = None) -> str | None:
        del env, explicit
        return None

    def user_auto_rules(self, env: Mapping[str, str]) -> list[str] | None:
        del env
        return []


class FakeHost:
    name = NAME

    def capabilities(self) -> HostCaps:
        return HostCaps(name=NAME, enforcement="enforced", covers=("write_scope", "ledger"))

    def render_instructions(self, home: Home) -> list[Path]:
        slots = self.text_slots()
        written: list[Path] = []
        for name, source in SKILLS.items():
            target = home.root / ".fake" / "skills" / name / "SKILL.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(render.render_file(SOURCES / source, slots))
            written.append(target)
        agents = home.root / "AGENTS.md"
        agents.write_text("# TaskSteward 数据目录（fake host）\n", encoding="utf-8")
        return [agents, *written, *render_roles(home.root, slots)]

    def render_sources(self) -> frozenset[str]:
        return frozenset({"tests/fixtures/fake_host/__init__.py"})

    def text_slots(self) -> Mapping[str, str] | None:
        return slot_texts()

    def vocabulary(self) -> HostVocabulary:
        return VOCABULARY

    def hook_codec(self) -> Any:
        return FakeCodec()

    def call_identity(self, env: Mapping[str, str], meta: object) -> CallIdentity | None:
        if isinstance(meta, dict):
            found = cast("dict[str, Any]", meta).get(META_KEY)
            if isinstance(found, str) and found:
                return CallIdentity(session_id=found)
        value = env.get(SESSION_ENV)
        return CallIdentity(session_id=value) if value else None

    def install_hint(self, home: Home) -> str:
        return f"fake host: nothing to install for {home.root}"

    def update_plugin(self, env: Mapping[str, str]) -> dict[str, Any]:
        del env
        return {"updated": False, "reason": "fake host"}

    def render_restart(self) -> str:
        return "Fake 会话重新开始后生效"

    def installed_copies(self, env: Mapping[str, str]) -> list[dict[str, Any]]:
        del env
        return []

    def setup_steps(self) -> Any:
        return FakeSetup()

    def auto_mode_rules(self) -> tuple[str, ...]:
        return ()

    def session_notice(self, env: Mapping[str, str]) -> str | None:
        del env
        return None

    def turns(self) -> TurnReader:
        return cast("TurnReader", NoTurns())

    def session_inbox(self) -> SessionInbox | None:
        return None

    def app_process(self) -> AppProcess | None:
        return None

    def owned_file(self, home: Home, path: Path) -> str | None:
        del home
        return WORDS["settings_reason"] if path.name == "fake-settings.json" else None

    def memory_file(self, path: Path) -> str | None:
        return "worker 不写 fake 的记忆" if ".fake-memory" in path.parts else None

    def default_config(self) -> Mapping[str, Any]:
        return {
            "plugins": {"sessions": [ADAPTER, "codex-app-server", "codex-exec"]},
            "roles": {
                "orchestrator": {"session": ADAPTER},
                "worker": {"session": ADAPTER},
                "routine": {"session": ADAPTER},
            },
            "scheduling": {"spare": {"enabled": False, "count": 0}},
            "update": {"auto_on_app_close": False},
        }

    def skills_dir(self, home: Home) -> Path:
        return home.root / ".fake" / "skills"

    def clear_worker_settings(self, workdir: Path) -> bool:
        del workdir
        return False

    def session_files_dir(self, session_id: str | None, env: Mapping[str, str]) -> Path | None:
        del session_id, env
        return None


class FakeApp:
    name = ADAPTER

    def capabilities(self) -> SessionCaps:
        return FAKE_APP

    def session_href(self, session_ref: str) -> str | None:
        return f"fake://session/{session_ref}"

    def check_worktree(self, worktree: Mapping[str, Any]) -> list[str]:
        if not worktree.get("path"):
            return ["fake-app 的回执须带 worktree.path"]
        # The host's own reading of its receipt: it never makes a branch named like this.
        return ["fake-app 不会建这个分支"] if worktree.get("branch") == "not-ours" else []


HOST = FakeHost()


def register() -> Registration:
    return Registration(
        name="tsw-fake-host",
        plugin_api=PLUGIN_API,
        host_integrations={NAME: HOST},
        sessions={ADAPTER: FakeApp()},
        permission_names={NAME: {"ask": "ask", "edits": "edits", "auto": "auto", "full": "full"}},
        call_identities={"fake": HOST.call_identity},
    )
