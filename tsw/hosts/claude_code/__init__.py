"""The Claude Code host plugin (DN049 §3.1, DN012 §3, CC012): the host integration
``claude-code`` and the session adapters ``claude-app`` and ``claude-headless``.

Everything that is Claude Code's own lives in this package: the generated files and the install
hint (:mod:`.integration`), the plugin install and the user settings (:mod:`.install`), the
plugin copies (:mod:`.plugin_copy`), the transcript a turn's origin is read from
(:mod:`.transcript`), the hook input and output (:mod:`.hooks`) and the Dashboard's delivery
into running sessions (:mod:`.session_inbox`). The core reaches them through :class:`ClaudeCode`.
"""

from __future__ import annotations

from collections.abc import Mapping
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

NAME = "claude-code"
# Claude Code's words in what the core tells the model (DN049 §3.6): the tools of the Claude
# app and the WorkIQ connector as a Claude session names them.
WORDS: dict[str, str] = {
    "send_message": "mcp__ccd_session_mgmt__send_message",
    "archive_session": "mcp__ccd_session_mgmt__archive_session",
    "set_title": "mcp__ccd_session_mgmt__set_session_title",
    "clear_session": "mcp__ccd_session_mgmt__clear_session",
    "change_directory": "mcp__ccd_directory__change_directory",
    "start_session": "start_session",
    "set_title_short": "set_session_title",
    "archive_session_short": "archive_session",
    "ask_box": "wrap_up",
    "timer_create": "CronCreate",
    "timer_delete": "CronDelete",
    "teams_fetch": "mcp__workiq__fetch",
    "app": "Claude app",
    "app_session": "Claude 会话",
    "host_session_label": "Claude Code 会话",
    "plugin_label": "Claude Code 插件",
    "settings_label": "Claude Code 用户设置",
    "get_session": "mcp__ccd_session_mgmt__get_session",
    "detach_session": "mcp__ccd_session_mgmt__detach_session",
    "get_session_short": "get_session",
    "detach_session_short": "detach_session",
    "settings_reason": (
        "数据目录根目录的 CLAUDE.md、.claude/settings*.json 与 .claude/skills/ 由 tsw host "
        "render 生成，会话不能修改：改来源后重新运行 tsw host render；权限问题告诉用户，由用户决定"
    ),
}
SESSION_MARKERS = ("CLAUDE_CODE_HOST_SESSION_ID", "CLAUDECODE")
PERMISSION_NAMES = {
    "ask": "default",
    "edits": "acceptEdits",
    "auto": "auto",
    "full": "bypassPermissions",
}
SESSION_URL = "claude://claude.ai/epitaxy/{ref}"

CLAUDE_APP = SessionCaps(
    host=NAME,
    execution="delegated",
    interactive=True,
    oneshot=False,
    read_only_enforced=False,
    incremental=False,
    user_direct_chat=True,
    wake="push",
    dispatch_window=True,
    prestart=True,
    reuse_session=True,
    open_existing_dir=True,
    timer=True,  # CronCreate in the session (CC019)
    timer_days=7,  # recurring CronCreate tasks expire after seven days
    detach=True,  # side-sessions-event on every turn; detach_session (CC019 §1)
    move_into_dir=True,  # change_directory into a folder the session made (DN038, T363)
)
# ``claude -p`` started by tsw with only read-only tools (CC004).
CLAUDE_HEADLESS = SessionCaps(
    host=NAME,
    execution="direct",
    interactive=False,  # not verified for workers yet (DN013 §3)
    oneshot=True,
    read_only_enforced=True,  # --tools Read,Grep,Glob, dontAsk
    incremental=True,
    user_direct_chat=False,
    wake="none",
    dispatch_window=False,
    prestart=False,
    reuse_session=True,
    open_existing_dir=True,
)


class ClaudeCode:
    """The ``claude-code`` host integration."""

    name = NAME

    def capabilities(self) -> HostCaps:
        return HostCaps(
            name=NAME,
            enforcement="enforced",
            covers=("write_scope", "push", "pr", "ledger", "hashing", "session_start"),
            dashboard_delivery=True,
            update_on_app_close=True,
        )

    def render_instructions(self, home: Home) -> list[Path]:
        from tsw.hosts.claude_code import integration  # noqa: PLC0415

        return integration.render_instructions(home)

    def render_sources(self) -> frozenset[str]:
        from tsw.hosts.claude_code import integration  # noqa: PLC0415

        return integration.RENDER_SOURCES

    def text_slots(self) -> Mapping[str, str] | None:
        return None  # the sources' slots hold Claude Code's text (DN049 §3.5)

    def vocabulary(self) -> HostVocabulary:
        return VOCABULARY

    def hook_codec(self) -> Any:
        from tsw.hosts.claude_code.hooks import CODEC  # noqa: PLC0415

        return CODEC

    def call_identity(self, env: Mapping[str, str], meta: object) -> CallIdentity | None:
        del env, meta
        return None  # the session is the process environment's (CLAUDE_CODE_HOST_SESSION_ID)

    def install_hint(self, home: Home) -> str:
        from tsw.hosts.claude_code import integration  # noqa: PLC0415

        return integration.install_hint(home)

    def update_plugin(self, env: Mapping[str, str]) -> dict[str, Any]:
        from tsw.hosts.claude_code import plugin_copy  # noqa: PLC0415

        return plugin_copy.update(env)

    def render_restart(self) -> str:
        from tsw.hosts.claude_code import plugin_copy  # noqa: PLC0415

        return plugin_copy.RENDER_RESTART

    def installed_copies(self, env: Mapping[str, str]) -> list[dict[str, Any]]:
        from tsw.hosts.claude_code import plugin_copy  # noqa: PLC0415

        return plugin_copy.installed_copies(env)

    def setup_steps(self) -> Any:
        from tsw.hosts.claude_code import install  # noqa: PLC0415

        return install

    def auto_mode_rules(self) -> tuple[str, ...]:
        from tsw.hosts.claude_code import integration  # noqa: PLC0415

        return integration.AUTO_MODE_RULES

    def session_notice(self, env: Mapping[str, str]) -> str | None:
        from tsw.hosts.claude_code import plugin_copy  # noqa: PLC0415

        return plugin_copy.session_hint(env)

    def turns(self) -> TurnReader:
        from tsw.hosts.claude_code import transcript  # noqa: PLC0415

        return cast("TurnReader", transcript)

    def session_inbox(self) -> SessionInbox | None:
        from tsw.hosts.claude_code import session_inbox  # noqa: PLC0415

        return cast("SessionInbox", session_inbox)

    def app_process(self) -> AppProcess | None:
        return APP

    def owned_file(self, home: Home, path: Path) -> str | None:
        from tsw.hosts.claude_code import integration  # noqa: PLC0415

        return integration.SETTINGS_REASON if integration.is_generated(home, path) else None

    def memory_file(self, path: Path) -> str | None:
        del path
        return None  # no longer a guardrail (CC008 §5.1, decision 0008)

    def default_config(self) -> Mapping[str, Any]:
        return {}  # the core's defaults are Claude Code's

    def skills_dir(self, home: Home) -> Path:
        return home.root / ".claude" / "skills"

    def clear_worker_settings(self, workdir: Path) -> bool:
        from tsw.hosts.claude_code import integration  # noqa: PLC0415

        return integration.clear_worker_settings(workdir)

    def session_files_dir(self, session_id: str | None, env: Mapping[str, str]) -> Path | None:
        del session_id, env
        return None


def _is_app_main(proc: Any) -> bool:
    """Claude app's main process: ``claude.exe`` without Electron's ``--type=`` (its helpers)
    and without ``--output-format`` (the Claude Code CLI a session runs) (CC033)."""
    if proc.command is None:
        return False
    return "--type=" not in proc.command and "--output-format" not in proc.command


APP = AppProcess(image="claude.exe", label="Claude app", is_main=_is_app_main)


VOCABULARY = HostVocabulary(words=WORDS, session_markers=SESSION_MARKERS)


class ClaudeApp:
    """The ``claude-app`` session adapter (CC013)."""

    name = "claude-app"

    def capabilities(self) -> SessionCaps:
        return CLAUDE_APP

    def session_href(self, session_ref: str) -> str | None:
        from urllib.parse import quote  # noqa: PLC0415

        return SESSION_URL.format(ref=quote(session_ref, safe=""))

    def check_worktree(self, worktree: Mapping[str, Any]) -> list[str]:
        del worktree
        return ["claude-app 的会话在 tsw 建的目录中启动，回执不带 worktree"]


class ClaudeHeadless:
    """The ``claude-headless`` reviewer (CC004)."""

    name = "claude-headless"

    def capabilities(self) -> SessionCaps:
        return CLAUDE_HEADLESS

    def session_href(self, session_ref: str) -> str | None:
        del session_ref
        return None

    def check_worktree(self, worktree: Mapping[str, Any]) -> list[str]:
        del worktree
        return ["claude-headless 是一次性的评审会话，没有 worktree"]


HOST = ClaudeCode()


def register() -> Registration:
    return Registration(
        name="tsw-claude",
        plugin_api=PLUGIN_API,
        host_integrations={NAME: HOST},
        sessions={"claude-app": ClaudeApp(), "claude-headless": ClaudeHeadless()},
        permission_names={NAME: PERMISSION_NAMES},
    )
