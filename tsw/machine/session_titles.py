# Tool inputs and host tool results are untyped JSON walked field by field.
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false
"""Worker session titles and their archive (DN037, T272, T302, T423).

A session's title can only be changed by a session in the host, never by tsw itself. Renames
are best effort (the user's decision of 2026-12-07, M-T423-2): a session whose title is not the
one its task's state calls for is renamed, whoever set its title; a host that asks the user
before replacing a title they set (the Claude app, T272 live test) leaves that to the user, and
a refusal is recorded as failed. Each wanted title is asked for once: once its rename is
recorded, what the host shows (cut or re-cased by the Copilot app) is not compared again.
Who renames is the adapter's ``rename_peer``: the main session, or the session itself.

- ``base_title`` / ``creation_title``: the title ``attempt_start`` hands out.
- ``wanted``: the title the task's state calls for, a status prefix and the base; ``due``
  lists the sessions whose title or archive has not caught up (``attention`` ``sessions``, the
  routine job ``session-scan`` and the orchestrator's Stop hook).
- ``session_check`` compares what ``get_session`` returned and says what to do next;
  ``session_record`` records what the host tool did. Neither changes a task's state.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from typing import Any

from tsw.commands import Command, CommitContext
from tsw.config import EffectiveConfig
from tsw.errors import rejected
from tsw.events import EventDraft
from tsw.machine.base import ToolEnv, flag, opt_text, text, tool
from tsw.machine.model import attempt, task
from tsw.plugins.catalog import SESSIONS

BASE_LIMIT = 50  # characters of a default base title (task id and task title)
# Attempt phases whose session may still be there and is tsw's to look after.
WITH_SESSION = ("standby", "live", "stopped")
ACTIONS = ("title", "archive")
EVIDENCE_CHARS = 500  # of a host tool's result kept in the event


def base_title(task_id: str, task_title: str, given: str | None) -> str:
    """The base a session's titles are made of: the main session's short title, or the task's
    id and title cut to ``BASE_LIMIT`` characters."""
    if given and given.strip():
        return given.strip()
    return f"{task_id} {task_title}".strip()[:BASE_LIMIT].rstrip()


def _prefixed(prefix: Any, base: str) -> str:
    chosen = str(prefix or "").strip()
    return f"{chosen} {base}" if chosen else base


def creation_title(base: str, purpose: str, config: EffectiveConfig) -> str:
    """The title a session is created with: a prestarted one says first that it is on standby
    (``sessions.title_on_standby``, T302)."""
    if purpose == "prestart":
        return _prefixed(config.get("sessions.title_on_standby"), base)
    return base


def wanted(status: str, phase: str, base: str, config: EffectiveConfig) -> tuple[str, str]:
    """The title the task's state calls for, and why (DN037)."""
    if phase == "standby":
        return creation_title(base, "prestart", config), "standby"
    if status == "accepted":
        return _prefixed(config.get("sessions.title_on_accept"), base), "accepted"
    if status == "cancelled":
        return _prefixed(config.get("sessions.title_on_cancel"), base), "cancelled"
    return base, "dispatch"


def _rows(conn: sqlite3.Connection, where: str = "", args: tuple[Any, ...] = ()) -> list[Any]:
    phases = ", ".join(f"'{p}'" for p in WITH_SESSION)
    # A closed attempt of a finished task may keep its session, for instance a standby session
    # closed before the task was cancelled (sessions.archive_on_archive false): it still gets
    # its prefix. get_session tells whether it is still there. An archived task's sessions
    # still open are archived, never renamed (T302).
    return conn.execute(
        "SELECT s.*, a.phase, a.session_ref, a.adapter, t.status, t.revision FROM session_titles s "
        "JOIN attempts a ON a.task_id = s.task_id AND a.attempt = s.attempt "
        "JOIN tasks t ON t.task_id = s.task_id "
        f"WHERE a.session_ref IS NOT NULL AND (a.phase IN ({phases}) OR (a.phase = 'closed' "
        "AND t.status IN ('accepted', 'cancelled'))) "
        f"AND s.missing = 0 {where} "
        "ORDER BY s.task_id, s.attempt",
        args,
    ).fetchall()


def archive_via(row: Mapping[str, Any], config: EffectiveConfig) -> str | None:
    """The setting that has this session archived now, if any (DN037): an accepted task's
    with ``sessions.archive_on_accept``, an archived task's with ``sessions.archive_on_archive``
    (T302). A closed attempt's session was disposed of already."""
    if row["phase"] == "closed":
        return None
    if row["status"] == "accepted" and config.get("sessions.archive_on_accept"):
        return "sessions.archive_on_accept"
    if row["status"] == "archived" and config.get("sessions.archive_on_archive"):
        return "sessions.archive_on_archive"
    return None


def _next(row: Mapping[str, Any], config: EffectiveConfig) -> dict[str, Any] | None:
    """What a session still needs, if anything: its title first, then the archive
    (``archive_via``). An archived task's session is only archived, never renamed. ``state``
    is ``failed`` once a host tool failed on exactly this step."""
    item: dict[str, Any] = {
        "task_id": row["task_id"],
        "attempt": row["attempt"],
        "session_id": row["session_ref"],
    }
    via = archive_via(row, config)
    if row["status"] == "archived":
        if via is None:
            return None
        state = "failed" if row["archive_failed"] else "due"
        return {**item, "reason": "archived", "action": "archive", "via": via, "state": state}
    title, reason = wanted(str(row["status"]), str(row["phase"]), str(row["base"]), config)
    item["reason"] = reason
    title_item = {**item, "action": "title", "title": title}
    open_title = row["user_title"] is None and title != row["known"]
    if open_title and row["failed_title"] != title:
        return {**title_item, "state": "due"}
    if via is not None:
        # Archived whatever became of the title: the user turned the archive on.
        state = "failed" if row["archive_failed"] else "due"
        return {**item, "action": "archive", "via": via, "state": state}
    if open_title:
        return {**title_item, "state": "failed"}
    return None


def due(conn: sqlite3.Connection, config: EffectiveConfig) -> list[dict[str, Any]]:
    """The sessions whose title or archive has not caught up with their task (DN037).

    Items a host tool already failed on are listed with ``state: failed``: nothing reminds of
    them again, and the main session may try once more. Sessions created before T272 have no
    recorded title and are not listed.
    """
    found = (_next(row, config) for row in _rows(conn))
    return [item for item in found if item is not None]


def pending(conn: sqlite3.Connection, config: EffectiveConfig) -> list[dict[str, Any]]:
    """The items still to do (not failed): what the Stop hook and ``session-scan`` act on."""
    return [item for item in due(conn, config) if item["state"] == "due"]


def _current(conn: sqlite3.Connection, task_id: str, attempt_id: str) -> dict[str, Any]:
    rows = _rows(conn, "AND s.task_id = ? AND s.attempt = ?", (task_id, attempt_id))
    if not rows:
        task(conn, task_id)
        if attempt(conn, task_id, attempt_id) is None:
            raise rejected("attempt 不存在", reason="invalid_attempt")
        raise rejected(
            "这个 attempt 没有 tsw 记下的会话标题（T272 之前创建），或会话已不在 tsw 管理之下",
            reason="no_session_title",
        )
    return dict(rows[0])


def _observed(raw: Any) -> dict[str, Any] | None:
    """The ``get_session`` result as an object (``sessionId``, ``title``, ``isArchived``); a
    text result is parsed as JSON. A host whose result has no ``title`` but a ``name`` and an
    ``id`` (the Copilot app, CP013) is read with those. None when it is not a session."""
    value = raw
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, Mapping):
        return None
    found = dict(value)
    if not isinstance(found.get("title"), str) and isinstance(found.get("name"), str):
        found["title"] = found["name"]
        if found.get("sessionId") is None and isinstance(found.get("id"), str):
            found["sessionId"] = found["id"]
    return found if isinstance(found.get("title"), str) else None


def _evidence(raw: Any) -> str:
    shown = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
    return str(shown)[:EVIDENCE_CHARS]


def _event(row: Mapping[str, Any], **data: Any) -> EventDraft:
    return EventDraft(
        type="attempt.session_updated",
        task_id=str(row["task_id"]),
        revision=int(row["revision"]),
        attempt=str(row["attempt"]),
        data={"attempt": row["attempt"], "session_ref": row["session_ref"], **data},
    )


def _closed(row: Mapping[str, Any], evidence: str, disposition: str, via: str) -> EventDraft:
    """``attempt.closed`` after the archive ``via`` (a ``sessions`` setting) asks for."""
    return EventDraft(
        type="attempt.closed",
        task_id=str(row["task_id"]),
        revision=int(row["revision"]),
        attempt=str(row["attempt"]),
        data={
            "attempt": row["attempt"],
            "evidence": evidence,
            "disposition": disposition,
            "via": via,
        },
    )


def _cmd(env: ToolEnv, op: str, inp: Mapping[str, Any], build: Any) -> Command:
    return Command(
        actor=env.caller.actor(),
        input={"op": op, **inp},
        build=build,
        command_id=opt_text(inp, "command_id"),
    )


@tool(
    "session_check",
    "orchestrator",
    description=(
        "worker 会话的标题与归档（DN037）：交上 get_session 的返回原样，tsw 比较当前"
        "标题与应有的标题，返回下一步（rename / archive / none）；改名尽力而为，"
        "会话不存在、已是应有标题时直接记录，不再调用宿主工具"
    ),
)
def session_check(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    attempt_id = text(inp, "attempt")
    raw = inp.get("observed")
    gone = flag(inp, "missing")
    output: dict[str, Any] = {}

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = _current(ctx.conn, task_id, attempt_id)
        item = _next(row, env.config)
        if item is None:
            output.update(action="none", note="这个会话的标题与归档都已跟上任务状态")
            return []
        seen = _observed(raw)
        if seen is not None and seen.get("sessionId") not in (None, row["session_ref"]):
            raise rejected(
                "observed 不是这个 attempt 的会话",
                reason="session_mismatch",
                session_ref=row["session_ref"],
            )
        if gone or (seen is not None and seen.get("isArchived") is True):
            output.update(action="none", outcome="missing")
            via = archive_via(row, env.config)
            gone_note = f"会话已不存在或已归档：{_evidence(raw)}"
            if item["action"] == "archive" and via is not None:
                # Nothing left to archive: the receipt says why (DN037).
                return [_closed(row, gone_note, "missing", via)]
            missing = _event(
                row,
                action=item["action"],
                outcome="missing",
                reason=item["reason"],
                evidence=_evidence(raw),
            )
            # Gone before its title was done: the archive it was still due is settled too, or
            # the attempt would stay live with no receipt (PR #43 review).
            if via is not None:
                return [missing, _closed(row, gone_note, "missing", via)]
            return [missing]
        if seen is None:
            raise rejected(
                "observed 应为 get_session 的返回（含 title）；会话不存在时给 missing: true",
                reason="invalid_input",
                field="observed",
            )
        if item["action"] == "archive":
            held = _hold_archive(ctx.conn, env.config, row)
            if held:
                # Archiving would delete a worktree the host made that still holds work
                # (DN049 §3.2 item 7): not yet; it comes up again once that is settled.
                output.update(action="hold", reasons=held, note="暂不归档：" + "；".join(held))
                return []
            output.update(action="archive", session_id=row["session_ref"])
            return []
        title, current = str(item["title"]), str(seen["title"])
        if current == title:
            output.update(action="none", outcome="already", title=title)
            return [
                _event(
                    row,
                    action="title",
                    outcome="already",
                    title=title,
                    observed=current,
                    reason=item["reason"],
                )
            ]
        # Best effort (DN037, T423): renamed whoever set the title; a host that asks the user
        # first leaves it to them.
        output.update(action="rename", session_id=row["session_ref"], title=title)
        caps = SESSIONS.get(str(row.get("adapter") or ""))
        if caps is not None and not caps.rename_peer:
            # The host lets a session rename only itself: the main session asks it to.
            output["by"] = "session"
        # Remember what was asked for: its rename may happen without a record.
        return [
            _event(
                row,
                action="title",
                outcome="asked",
                title=title,
                observed=current,
                reason=item["reason"],
            )
        ]

    command = _cmd(env, "session_check", inp, build)
    command.output = output
    return command


@tool(
    "session_record",
    "orchestrator",
    description=(
        "记录 {w:set_title_short} / {w:archive_session_short} 的结果（DN037）："
        "改名成功或失败、归档成功"
        "（attempt.closed）或失败；不改变任务状态"
    ),
)
def session_record(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    attempt_id = text(inp, "attempt")
    action = text(inp, "action")
    result = text(inp, "result")
    ok = flag(inp, "ok")
    if action not in ACTIONS:
        raise rejected("action 必须是 title 或 archive", reason="invalid_input", field="action")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = _current(ctx.conn, task_id, attempt_id)
        item = _next(row, env.config)
        if action == "title":
            title = text(inp, "title")
            ours = row["user_title"] is None and title != row["known"]
            if ok and ours and title == row["asked"]:
                # A rename that happened is recorded even when the task moved on before its
                # record (accepted in a terminal meanwhile): tsw then knows the title it left,
                # and the next check renames again instead of taking it for the user's.
                # The item may be the archive by now (a prefix emptied meanwhile): no title.
                current = item is not None and item.get("title") == title
                reason = item["reason"] if item is not None and current else None
                return [
                    _event(
                        row,
                        action="title",
                        outcome="renamed",
                        title=title,
                        reason=reason or "superseded",
                        result=result[:EVIDENCE_CHARS],
                    )
                ]
            if item is None or item["action"] != "title":
                raise rejected(
                    "这个会话现在不需要改标题（先 session_check）",
                    reason="not_due",
                    due=item and item["action"],
                )
            if title != item["title"]:
                raise rejected(
                    "title 不是现在应有的标题（任务状态已变化？先 session_check）",
                    reason="title_outdated",
                    wanted=item["title"],
                )
            return [
                _event(
                    row,
                    action="title",
                    outcome="renamed" if ok else "failed",
                    title=title,
                    reason=item["reason"],
                    result=result[:EVIDENCE_CHARS],
                )
            ]
        if item is None or item["action"] != action:
            raise rejected(
                "这个会话现在不需要这一步（先 session_check）",
                reason="not_due",
                due=item and item["action"],
            )
        if ok:
            # The tool receipt of the configured disposition (DN037, DN002 §6).
            return [_closed(row, result[:EVIDENCE_CHARS], "archived", str(item["via"]))]
        return [
            _event(
                row,
                action="archive",
                outcome="failed",
                reason=item["reason"],
                result=result[:EVIDENCE_CHARS],
            )
        ]

    return _cmd(env, "session_record", inp, build)


def _hold_archive(
    conn: sqlite3.Connection, config: EffectiveConfig, row: Mapping[str, Any]
) -> list[str]:
    """Why the session may not be archived yet: its host deletes the worktree it made when the
    session is archived (``close_deletes_dir``) and that worktree still has uncommitted changes
    or commits that are neither merged nor pushed (DN049 §3.2 item 7). tsw itself never deletes
    or moves a registered worktree."""
    caps = SESSIONS.get(str(row.get("adapter") or ""))
    if caps is None or not caps.close_deletes_dir:
        return []
    from tsw.host.identity import adopted_worktrees  # noqa: PLC0415 - identity reads plugins
    from tsw.workspace import safe_to_close  # noqa: PLC0415

    task = conn.execute("SELECT repo FROM tasks WHERE task_id = ?", (row["task_id"],)).fetchone()
    repositories: dict[str, Any] = config.get("repositories", {}) or {}
    remote = str(
        (repositories.get(str(task["repo"] if task else "")) or {}).get("remote") or "origin"
    )
    problems: list[str] = []
    for path in adopted_worktrees(conn, str(row["task_id"]), str(row["attempt"])):
        problems.extend(f"{path}：{p}" for p in safe_to_close(path, remote))
    return problems
