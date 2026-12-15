"""The GitHub Copilot app host plugin (CP001–CP019, DN049 §5): the host integration ``copilot``
and the session adapter ``copilot-app``.

Everything that is Copilot's own lives in this package: the generated instructions, skills and
user-level wiring (:mod:`.integration`), the hook input and output (:mod:`.hooks`), the slot texts
of the shared instructions (:mod:`.slots`, ``slots.md``) and the install steps (:mod:`.install`).
The core reaches them through :class:`Copilot`; nothing here is imported by the core except
through :func:`register` (``tsw/plugins/registry.py``).

The session adapter ``copilot-app`` is delegated: the main session runs ``create_session``,
``get_session``, ``send_session_message`` and ``archive_session`` itself (CP013). The app makes the
worker's worktree (``host_worktree``), deletes it when the session is archived
(``close_deletes_dir``), cannot move a session (``move_into_dir`` false, no spare pool) and may
lose a message it accepted when it restarts (``durable_delivery`` false, CP010 §3).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

from tsw.home import Home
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

NAME = "copilot"
ADAPTER = "copilot-app"
# The MCP server tsw registers in the app (``~/.copilot/mcp-config.json``): its tools are
# ``tsw-<tool>`` in the app's hooks (CP001 §3.3 item 4).
MCP_SERVER = "tsw"
# Each MCP call's ``_meta`` as tsw's ``preMcpToolCall`` hook fills it (CP012 §2.2).
META_SESSION = "tsw/sessionId"
META_CWD = "tsw/cwd"
# What the app sets in the environment of the processes it starts for a session (CP012 §2.2):
# right in an MCP server's (one per session), not in a hook's.
SESSION_ENV = "COPILOT_AGENT_SESSION_ID"
CWD_ENV = "COPILOT_SESSION_CWD"

# Copilot's words in what the core tells the model (DN049 §3.6, CP006 §3): the app's session
# tools as its sessions name them. ``detach_session``, ``clear_session`` and
# ``change_directory`` have no app tool: the capabilities keep the core from asking for them
# (``detach``, ``move_into_dir`` false); the words say so when a text still names them.
WORDS: dict[str, str] = {
    "send_message": "send_session_message",
    "archive_session": "archive_session",
    "set_title": "rename_session",
    "clear_session": "（Copilot app 没有清空会话的工具，按 DN019 §7 换代）clear_session",
    "change_directory": "（Copilot app 的会话不能换目录）change_directory",
    "start_session": "create_session",
    "set_title_short": "rename_session",
    "archive_session_short": "archive_session",
    "get_session": "get_session",
    "get_session_short": "get_session",
    "detach_session": "（Copilot app 没有解除创建关系的工具）detach_session",
    "detach_session_short": "detach_session",
    "ask_box": "ask_user",
    "timer_create": "save_session_automation",
    "timer_delete": 'save_session_automation({"clear": true})',
    "teams_fetch": "workiq-fetch",
    "app": "GitHub Copilot app",
    "app_session": "Copilot 会话",
    "host_session_label": "Copilot app 会话",
    "plugin_label": "TaskSteward 的 Copilot 接线（用户级 hooks 与 MCP）",
    "settings_label": "Copilot 用户配置（~/.copilot 中的 hooks 与 mcp-config.json）",
    "settings_reason": (
        "数据目录中的 AGENTS.md、.github/skills/ 与 copilot/plugin/ 由 tsw host render 生成，"
        "会话不能修改"
    ),
}
SESSION_MARKERS = (SESSION_ENV,)
# Legacy host_permission_mode values for routine.start_requested only. App 1.7.0 has no
# permission override in kickoff; mode controls turn continuation, not tool approval (CP013).
PERMISSION_NAMES = {"ask": "interactive", "edits": "auto", "auto": "auto", "full": "auto"}
SESSION_URL = "ghapp://sessions/{ref}"


def _launch_options(model: str, effort: str) -> dict[str, str]:
    return {"mode": "interactive", "model": model, "reasoning_effort": effort}


COPILOT_APP = SessionCaps(
    host=NAME,
    execution="delegated",  # the session tools are the model's
    interactive=True,
    oneshot=False,
    read_only_enforced=False,
    incremental=False,
    user_direct_chat=True,
    wake="push",  # send_session_message and the idle notice (CP001 §3.2 item 4)
    dispatch_window=False,  # create_session works in any turn (item 1)
    prestart=False,  # nothing to prestart for (CP010 §2)
    reuse_session=True,
    open_existing_dir=False,  # create_session has no directory parameter
    timer=True,  # save_session_automation (item 5); no expiry seen
    timer_days=None,
    detach=False,  # no tool undoes the creator link (CP019 §1)
    host_worktree=True,  # workspace_type "worktree", read back with get_session (item 2)
    close_deletes_dir=True,  # archive_session deletes the worktree (item 2)
    move_into_dir=False,  # a session cannot change its directory: no spare pool
    durable_delivery=False,  # a restart drops accepted messages (item 6)
    rename_peer=False,  # rename_session renames only the calling session (CP013)
    clear_context=False,  # no tool clears a session: the routine session is replaced (CP019)
    launch_options=_launch_options,
)


_SAFE_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def session_files_dir(
    session_id: str | None,
    env: Mapping[str, str],
    home_fn: Callable[[Mapping[str, str]], Path],
) -> Path | None:
    """Return ``<COPILOT_HOME>/session-state/<session_id>/files`` when ``session_id`` is a safe
    single path segment, else None (CP029 §2, DN049 §10)."""
    if not session_id or not _SAFE_SESSION_ID.fullmatch(session_id):
        return None
    if session_id in (".", "..") or ".." in session_id:
        return None
    return home_fn(env) / "session-state" / session_id / "files"


def strip_long_path(value: str) -> str:
    """A path without the ``\\\\?\\`` prefix the app puts on hook and ``_meta`` paths (CP001
    §3.3 item 3); ``get_session`` gives them without it."""
    text = value.strip()
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[len("\\\\?\\UNC\\") :]
    if text.startswith(("\\\\?\\", "//?/")):
        return text[4:]
    return text


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def call_identity(env: Mapping[str, str], meta: object) -> CallIdentity | None:
    """The session of one MCP call (CP012 §2.2): ``_meta`` as tsw's ``preMcpToolCall`` hook
    filled it, else the MCP process's environment (one server process per session)."""
    found: Mapping[str, Any] = cast("Mapping[str, Any]", meta) if isinstance(meta, Mapping) else {}
    session = _text(found.get(META_SESSION))
    cwd = _text(found.get(META_CWD))
    if session is None:
        session = _text(env.get(SESSION_ENV))
        cwd = _text(env.get(CWD_ENV))
    if session is None:
        return None
    return CallIdentity(session_id=session, cwd=Path(strip_long_path(cwd)) if cwd else None)


class NoTurns:
    """Copilot keeps no record tsw reads a turn's origin from: the hooks see each message's
    wrapper (CP013) and the core decides from what they noted (CC008 CC-S6)."""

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


class Copilot:
    """The ``copilot`` host integration (CP012)."""

    name = NAME

    def capabilities(self) -> HostCaps:
        return HostCaps(
            name=NAME,
            # Hooks deny (CP001 §3.2 item 3); CP001 §4 V1 decides for the user-level hooks.
            enforcement="enforced",
            covers=("write_scope", "push", "pr", "ledger", "hashing", "session_start"),
            dashboard_delivery=True,  # github.exe session send (CP012 §2.4)
            update_on_app_close=False,  # the app's exit is not recognised (CP006 §4)
            # The app wraps what save_session_automation sends in <session_automation>
            # (CP008 §3): no <scheduled-task> tag needed, and workers set no timers.
            timer_marked=True,
            # The app opens relative Markdown links from ~/.copilot/session-state/<id>/files/
            # (CP029 §2, DN049 §10).
            session_files=True,
            # The app supports /mcp reload to restart the session's MCP server in place
            # (CP030 §2, DN049 §11).
            mcp_reload=True,
            message_questions=True,
        )

    def render_instructions(self, home: Home) -> list[Path]:
        from tsw.hosts.copilot import integration  # noqa: PLC0415

        return integration.render_instructions(home)

    def render_sources(self) -> frozenset[str]:
        from tsw.hosts.copilot import integration  # noqa: PLC0415

        return integration.RENDER_SOURCES

    def text_slots(self) -> Mapping[str, str] | None:
        from tsw.hosts.copilot import slots  # noqa: PLC0415

        return slots.texts()

    def vocabulary(self) -> HostVocabulary:
        return VOCABULARY

    def hook_codec(self) -> Any:
        from tsw.hosts.copilot.hooks import CODEC  # noqa: PLC0415

        return CODEC

    def call_identity(self, env: Mapping[str, str], meta: object) -> CallIdentity | None:
        return call_identity(env, meta)

    def install_hint(self, home: Home) -> str:
        from tsw.hosts.copilot import integration  # noqa: PLC0415

        return integration.install_hint(home)

    def update_plugin(self, env: Mapping[str, str]) -> dict[str, Any]:
        from tsw.hosts.copilot import install  # noqa: PLC0415

        return install.update_wiring(env)

    def render_restart(self) -> str:
        from tsw.hosts.copilot import integration  # noqa: PLC0415

        return integration.RENDER_RESTART

    def installed_copies(self, env: Mapping[str, str]) -> list[dict[str, Any]]:
        from tsw.hosts.copilot import install  # noqa: PLC0415

        return install.installed_copies(env)

    def setup_steps(self) -> Any:
        from tsw.hosts.copilot import install  # noqa: PLC0415

        return install

    def auto_mode_rules(self) -> tuple[str, ...]:
        return ()  # the app has no standing permission rules (CP008 §4)

    def session_notice(self, env: Mapping[str, str]) -> str | None:
        from tsw.hosts.copilot import install  # noqa: PLC0415

        return install.session_hint(env)

    def turns(self) -> TurnReader:
        return cast("TurnReader", NoTurns())

    def session_inbox(self) -> SessionInbox | None:
        from tsw.hosts.copilot import session_inbox  # noqa: PLC0415

        return cast("SessionInbox", session_inbox)

    def app_process(self) -> AppProcess | None:
        return None

    def owned_file(self, home: Home, path: Path) -> str | None:
        from tsw.hosts.copilot import integration  # noqa: PLC0415

        return WORDS["settings_reason"] if integration.is_generated(home, path) else None

    def memory_file(self, path: Path) -> str | None:
        del path
        return None  # the app's memory is a tool (store_memory), not a file a session writes

    def default_config(self) -> Mapping[str, Any]:
        return {
            "plugins": {
                "host_integration": NAME,
                # The reviewers setup offers (each found on the machine) must be listed here, or
                # choosing one fails the configuration's check.
                "sessions": [
                    ADAPTER,
                    "claude-headless",
                    "codex-app-server",
                    "codex-exec",
                    "copilot-cli",
                ],
            },
            "roles": {
                "orchestrator": {"session": ADAPTER, "model": "gpt-6.1-sol"},
                "worker": {"session": ADAPTER, "model": "gpt-6.1-sol"},
                "routine": {"session": ADAPTER, "model": "gpt-6.1-sol"},
            },
            "scheduling": {
                "prestart": {"enabled": False},
                "spare": {"enabled": False, "count": 0},
            },
            "update": {"reload": "reload_mcp", "auto_on_app_close": False},
        }

    def skills_dir(self, home: Home) -> Path:
        return home.root / ".github" / "skills"

    def clear_worker_settings(self, workdir: Path) -> bool:
        del workdir
        return False  # tsw never wrote settings into a Copilot worker's directory

    def session_files_dir(self, session_id: str | None, env: Mapping[str, str]) -> Path | None:
        """This Copilot session's own ``files/`` folder (CP029 §2, DN049 §10)."""
        from tsw.hosts.copilot import install  # noqa: PLC0415

        return session_files_dir(session_id, env, install.copilot_home)


VOCABULARY = HostVocabulary(words=WORDS, session_markers=SESSION_MARKERS)


class CopilotApp:
    """The ``copilot-app`` session adapter (CP013)."""

    name = ADAPTER

    def capabilities(self) -> SessionCaps:
        return COPILOT_APP

    def session_href(self, session_ref: str) -> str | None:
        from urllib.parse import quote  # noqa: PLC0415

        return SESSION_URL.format(ref=quote(session_ref, safe=""))

    def check_worktree(self, worktree: Mapping[str, Any]) -> list[str]:
        """``get_session``'s ``path`` and ``branch`` as the main session hands them back
        (CP010 §2): a path without the long-path prefix; the core checks the rest."""
        problems: list[str] = []
        path = worktree.get("path")
        if not isinstance(path, str) or not path.strip():
            problems.append("copilot-app 的回执须带 worktree.path（get_session 返回的 path）")
        elif path.strip().startswith(("\\\\?\\", "//?/")):
            problems.append("worktree.path 带 \\\\?\\ 前缀：用 get_session 返回的 path，原样交回")
        branch = worktree.get("branch")
        if branch is not None and not isinstance(branch, str):
            problems.append("worktree.branch 须为 get_session 返回的 branch（字符串）")
        return problems


HOST = Copilot()


def register() -> Registration:
    return Registration(
        name="tsw-copilot",
        plugin_api=PLUGIN_API,
        host_integrations={NAME: HOST},
        sessions={ADAPTER: CopilotApp()},
        permission_names={NAME: PERMISSION_NAMES},
        call_identities={NAME: call_identity},
    )
