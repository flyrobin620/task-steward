"""The Dashboard's 验收对话框 (DN024, T376).

「验收」 lists the task's open follow-ups; the user picks 转任务, 驳回 or 暂不处理 for any of them
(or none) and may add a comment to each. The app records the acceptance itself, as the user on
the ``status-app`` channel, like the plain button; then, when anything was picked or written, it
puts the choices into one sentence and delivers it to the orchestrator's inbox (sender
``tsw-dashboard``, the way 「新建任务」 does). That sentence is the user's word to the orchestrator,
the same as saying "T376 验收，F1、F3 转任务，F2 驳回" there; the orchestrator records the follow-up
decisions. The app records nothing about the follow-ups itself.

The first line of the message is the tag ``[TaskSteward Dashboard 验收 <task> <command_id>]``; the
orchestrator handles one ``command_id`` once, so sending again is safe. Retries of one submission
share its ``command_id``: the acceptance is not recorded twice (the ledger returns the first
result), and a message already written is not written again.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from tsw import lease
from tsw.config import EffectiveConfig, load_config
from tsw.errors import TswError
from tsw.host import delivery
from tsw.host.status import orchestrator_adapter, session_href
from tsw.ledger import Ledger
from tsw.machine.ask_user import DASHBOARD_ACCEPT_TAG
from tsw.machine.model import loads
from tsw.plugins import words as host_words
from tsw.plugins.words import w

DECISIONS = {"convert": "转任务", "dismiss": "驳回", "defer": "暂不处理"}
KINDS = {"remaining": "未完成", "out_of_scope": "范围外", "idea": "建议"}
MAX_COMMENT = 300
TITLE_CHARS = 40
# One submission's command_id, as the page makes it.
COMMAND_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")


def _number(follow_up_id: str) -> tuple[int, str]:
    tail = follow_up_id.rsplit("-", 1)[-1]
    return (int(tail), follow_up_id) if tail.isdigit() else (0, follow_up_id)


def open_follow_ups(conn: sqlite3.Connection, task_id: str) -> list[dict[str, Any]]:
    """The task's open follow-ups as the dialog lists them, in the order they were recorded."""
    out: list[dict[str, Any]] = []
    rows = conn.execute(
        "SELECT * FROM follow_ups WHERE task_id = ? AND status = 'open'", (task_id,)
    ).fetchall()
    # F-T001-2 before F-T001-10: by number, not as text.
    for row in sorted(
        rows, key=lambda r: (int(r["recorded_seq"]), _number(str(r["follow_up_id"])))
    ):
        by = loads(row["recorded_by"], {})
        who = str(by.get("role") or "")
        if by.get("attempt"):
            who += f"（{by['attempt']}）"
        out.append(
            {
                "follow_up_id": str(row["follow_up_id"]),
                "kind": str(row["kind"]),
                "kind_label": KINDS.get(str(row["kind"]), str(row["kind"])),
                "severity": row["severity"],
                "title": str(row["title"]),
                "detail": str(row["detail"]),
                "recheck_after": row["recheck_after"],
                "recorded_by": who,
                "recorded_at": str(row["recorded_at"]),
            }
        )
    return out


def handled(conn: sqlite3.Connection, ids: list[str]) -> list[dict[str, Any]]:
    """What became of follow-ups that are no longer open (shown locked in the dialog)."""
    out: list[dict[str, Any]] = []
    for follow_up_id in ids:
        row = conn.execute(
            "SELECT follow_up_id, status, converted_to FROM follow_ups WHERE follow_up_id = ?",
            (follow_up_id,),
        ).fetchone()
        if row is None:
            out.append({"follow_up_id": follow_up_id, "status": "missing"})
        else:
            out.append(
                {
                    "follow_up_id": follow_up_id,
                    "status": str(row["status"]),
                    "converted_to": row["converted_to"],
                }
            )
    return out


def listing(conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    """``GET /api/tasks/<task>/follow-ups``: what the dialog shows (read-only)."""
    row = conn.execute(
        "SELECT task_id, title, status, revision FROM tasks WHERE task_id = ?", (task_id,)
    ).fetchone()
    if row is None:
        return {"ok": False, "code": "not_found", "message": "没有这个任务"}
    return {
        "ok": True,
        "task_id": task_id,
        "title": str(row["title"]),
        "status": str(row["status"]),
        "revision": int(row["revision"]),
        "follow_ups": open_follow_ups(conn, task_id),
    }


class Invalid(ValueError):
    """A request the dialog should not have sent."""


def choices(body: Mapping[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """The follow-up ids the page listed and the picks or comments it sent, checked."""
    seen_in: Any = body.get("follow_ups_seen", [])
    if not isinstance(seen_in, list):
        raise Invalid("follow_ups_seen 应为编号数组")
    listed: list[Any] = list(seen_in)  # pyright: ignore[reportUnknownArgumentType]
    if not all(isinstance(s, str) and s for s in listed):
        raise Invalid("follow_ups_seen 应为编号数组")
    seen: list[str] = list(dict.fromkeys(str(s) for s in listed))
    picked_in: Any = body.get("follow_ups", [])
    if not isinstance(picked_in, list):
        raise Invalid("follow_ups 应为数组")
    entries: list[Any] = list(picked_in)  # pyright: ignore[reportUnknownArgumentType]
    picked: list[dict[str, Any]] = []
    ids: set[str] = set()
    for raw in entries:
        if not isinstance(raw, Mapping):
            raise Invalid("follow_ups 的每一项应为对象")
        entry: Mapping[str, Any] = raw  # pyright: ignore[reportUnknownVariableType]
        follow_up_id: Any = entry.get("follow_up_id")
        decision: Any = entry.get("decision")
        comment: Any = entry.get("comment") or ""
        if not isinstance(follow_up_id, str) or follow_up_id not in seen:
            raise Invalid("follow_ups 中的编号不在 follow_ups_seen 中")
        if follow_up_id in ids:
            raise Invalid(f"{follow_up_id} 出现了两次")
        if decision is not None and (not isinstance(decision, str) or decision not in DECISIONS):
            raise Invalid("decision 应为 convert、dismiss、defer 或 null")
        if not isinstance(comment, str) or len(comment) > MAX_COMMENT:
            raise Invalid(f"备注应为至多 {MAX_COMMENT} 个字符的文本")
        comment = " ".join(comment.split())
        if decision is None and not comment:
            continue
        ids.add(follow_up_id)
        picked.append({"follow_up_id": follow_up_id, "decision": decision, "comment": comment})
    return seen, picked


def words(
    task_id: str,
    revision: int,
    sequence: int | None,
    picked: list[dict[str, Any]],
    listed: list[dict[str, Any]],
) -> str:
    """The sentence the orchestrator receives after the tag: the user's picks, in list order."""
    titles = {f["follow_up_id"]: f["title"] for f in listed}
    where = f"revision {revision}" + (f"，账本序号 {sequence}" if sequence is not None else "")
    lines = [f"{task_id} 已在 Dashboard 中验收（{where}）。follow-up："]
    order = [f["follow_up_id"] for f in listed]
    chosen = {p["follow_up_id"]: p for p in picked}
    for follow_up_id in order:
        p = chosen.get(follow_up_id)
        if p is None:
            continue
        title = titles.get(follow_up_id, "")
        if len(title) > TITLE_CHARS:
            title = title[: TITLE_CHARS - 1] + "…"
        line = f"{follow_up_id}（{title}）" + (DECISIONS[p["decision"]] if p["decision"] else "")
        if p["comment"]:
            line += ("。" if p["decision"] else "") + f"备注：{p['comment']}"
        lines.append(line)
    rest = [i for i in order if i not in chosen]
    if rest:
        lines.append("未选：" + "、".join(rest))
    return "\n".join(lines)


def tagged(task_id: str, command_id: str, text: str) -> str:
    return DASHBOARD_ACCEPT_TAG.format(task_id=task_id, command_id=command_id) + text


def summary(picked: list[dict[str, Any]]) -> dict[str, int]:
    counts = {key: 0 for key in DECISIONS}
    for p in picked:
        if p["decision"]:
            counts[p["decision"]] += 1
    return counts


Accept = Callable[[], dict[str, Any]]


class Accepts:
    """The dialog's submissions in one Dashboard run, by command_id (DN024 item 7)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._done: dict[str, dict[str, Any]] = {}

    def submit(
        self,
        ledger: Ledger,
        config: EffectiveConfig,
        task_id: str,
        body: Mapping[str, Any],
        accept: Accept,
        *,
        sessions_dir: Path | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Accept the task (``accept`` records it), then send the picks to the orchestrator."""
        command_id = body.get("command_id")
        revision = body.get("revision")
        resend = body.get("resend", False)
        if (
            not isinstance(command_id, str)
            or not 8 <= len(command_id) <= 64
            or not (set(command_id) <= COMMAND_CHARS)
        ):
            return 400, {"ok": False, "message": "缺少或无效的 command_id"}
        if isinstance(revision, bool) or not isinstance(revision, int):
            return 400, {"ok": False, "message": "缺少页面上显示的 revision"}
        if not isinstance(resend, bool):
            return 400, {"ok": False, "message": "resend 应为布尔值"}
        try:
            seen, picked = choices(body)
        except Invalid as exc:
            return 400, {"ok": False, "message": str(exc)}
        digest = hashlib.sha256(
            json.dumps([task_id, revision, seen, picked], ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        with host_words.using_config(config), self._lock:
            known = self._done.get(command_id)
            if known is not None and known["digest"] != digest:
                return 409, {
                    "ok": False,
                    "code": "command_reused",
                    "message": "同一个 command_id 已用于另一次提交",
                }
            repeat = known is not None
            if known is None:
                status, first = self._accept(
                    ledger,
                    task_id,
                    revision,
                    seen=seen,
                    picked=picked,
                    resend=resend,
                    accept=accept,
                )
                if status != 200:
                    return status, first
                known = {"digest": digest, **first}
                self._done[command_id] = known
            return self._send(
                ledger,
                (task_id, command_id),
                known,
                resend=resend,
                repeat=repeat,
                sessions_dir=sessions_dir,
            )

    def _accept(
        self,
        ledger: Ledger,
        task_id: str,
        revision: int,
        *,
        seen: list[str],
        picked: list[dict[str, Any]],
        resend: bool,
        accept: Accept,
    ) -> tuple[int, dict[str, Any]]:
        with ledger.view() as conn:
            row = conn.execute(
                "SELECT status, revision FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                return 404, {"ok": False, "code": "not_found", "message": "没有这个任务"}
            listed = open_follow_ups(conn, task_id)
            current = [f["follow_up_id"] for f in listed]
            accepted_before = (
                resend and str(row["status"]) == "accepted" and int(row["revision"]) == revision
            )
            if not accepted_before and str(row["status"]) == "done" and set(current) != set(seen):
                return 409, {
                    "ok": False,
                    "code": "follow_ups_changed",
                    "message": "没有验收，也没有发出任何消息：follow-up 在你打开页面之后有变化",
                    "follow_ups": listed,
                    "handled": handled(conn, [i for i in seen if i not in current]),
                }
            # Titles for the words: the open ones, or (accepted earlier) what the page listed.
            if accepted_before:
                listed = [
                    {"follow_up_id": i, "title": str(r["title"]) if r else ""}
                    for i in seen
                    for r in [
                        conn.execute(
                            "SELECT title FROM follow_ups WHERE follow_up_id = ?", (i,)
                        ).fetchone()
                    ]
                ]
        longest = words(task_id, revision, 10**12, picked, listed) if picked else ""
        if len(tagged(task_id, "x" * 64, longest)) > delivery.MAX_CHARS:
            return 400, {
                "ok": False,
                "code": "too_long",
                "message": f"要发给主会话的话超过 {delivery.MAX_CHARS} 个字符：请缩短备注",
            }
        if accepted_before:
            # A resend after the app restarted: the task is accepted, only the words go out.
            result: dict[str, Any] = {"accepted_before": True, "task_id": task_id}
            sequence = None
        else:
            try:
                result = accept()
            except TswError as exc:
                already = (
                    exc.details.get("status") == "accepted"
                    or exc.details.get("reason") == "command_conflict"
                )
                reply: dict[str, Any] = {
                    "ok": False,
                    "code": exc.code.value,
                    "message": f"没有验收，也没有发出任何消息：{exc.message}",
                    **exc.details,
                }
                if already and picked:
                    # Perhaps this very submission, before the app restarted: the page may send
                    # the words again with resend (the orchestrator handles a command_id once).
                    reply["words"] = words(task_id, revision, None, picked, listed)
                return 409, reply
            sequence = int(result["sequence"])
        text = words(task_id, revision, sequence, picked, listed) if picked else ""
        return 200, {
            "accept": result,
            "words": text,
            "counts": summary(picked),
            "message": {"state": "none"} if not picked else {"state": "pending"},
        }

    def _send(
        self,
        ledger: Ledger,
        submission: tuple[str, str],
        known: dict[str, Any],
        *,
        resend: bool,
        repeat: bool,
        sessions_dir: Path | None,
    ) -> tuple[int, dict[str, Any]]:
        task_id, command_id = submission
        state = known["message"]["state"]
        due = state in ("pending", "not_sent") or (state == "unknown" and resend)
        if due:
            with ledger.view() as conn:
                main = lease.orchestrator_session(conn)
            if main is None:
                known["message"] = {
                    "state": "not_sent",
                    "code": "no_orchestrator",
                    "reason": f"还没有主会话：在 {w('app')} 中打开数据目录中的会话"
                    "（主会话）后再发送",
                }
            else:
                outcome = delivery.session_inbox().deliver(
                    main, tagged(task_id, command_id, known["words"]), sessions_dir
                )
                link = {
                    "session_id": main,
                    "href": session_href(orchestrator_adapter(load_config(ledger.home)), main),
                }
                if outcome.state == "written":
                    print(
                        f"tsw status: 已把 {task_id} 验收时的 follow-up 选择发给主会话", flush=True
                    )
                    known["message"] = {"state": "sent", **link}
                elif outcome.state == "unknown":
                    known["message"] = {
                        "state": "unknown",
                        **link,
                        "reason": outcome.detail or "写入时出错，不知道消息是否到达主会话",
                    }
                elif outcome.state == delivery.UNSUPPORTED:
                    # The host cannot deliver into sessions at all: a resend never would.
                    known["message"] = {
                        "state": "not_sent",
                        "code": delivery.UNSUPPORTED,
                        **link,
                        "reason": outcome.detail,
                    }
                elif outcome.state == "failed":
                    known["message"] = {
                        "state": "not_sent",
                        "code": "failed",
                        **link,
                        "reason": outcome.detail
                        or f"投递失败：在 {w('app')} 中打开主会话后点「重新发送」",
                    }
                else:
                    known["message"] = {
                        "state": "not_sent",
                        "code": "not_running",
                        **link,
                        "reason": "主会话不在运行（app 没开，或会话已关闭）："
                        f"在 {w('app')} 中打开主会话后点「重新发送」",
                    }
        return 200, {
            "ok": True,
            "task_id": task_id,
            # A retry of this submission: the acceptance was recorded by the first request.
            "duplicate": repeat,
            "accept": known["accept"],
            "counts": known["counts"],
            "words": known["words"],
            "message": known["message"],
        }
