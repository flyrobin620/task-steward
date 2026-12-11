"""The Dashboard's 「新建任务」: the user's request goes to the orchestrator as the user's words
(DN026, DN038, T363).

「＋ 新建任务」 beside the page's title (T375) opens the dialog; the words the user confirmed on
the page are written to the orchestrator's inbox (the session that holds or last held the
scheduling lease), the way the Dashboard delivers an answer to a worker (CC018 §1, sender
``tsw-dashboard``). The first line tags the message ``[TaskSteward Dashboard 新建任务
<command_id>]``; the orchestrator takes it in like anything the user says in its session
(``via: dashboard``), plans and dispatches it. That turn is not one the user typed in the app,
so a task needing a new session claims a spare one (or stays 待启动). Nothing is recorded here
and no spare is claimed.

A retry of the same submission (its ``command_id``) is answered from this process's memory and
never written again; after a restart the orchestrator recognises the tag's ``command_id``.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import sqlite3
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from tsw import lease
from tsw.config import EffectiveConfig
from tsw.errors import TswError
from tsw.host import delivery
from tsw.host import inbox as inbox_mod
from tsw.host.status import orchestrator_adapter, session_href
from tsw.ledger import Ledger
from tsw.machine.ask_user import DASHBOARD_TASK_TAG
from tsw.plugins import words as host_words
from tsw.plugins.catalog import SESSIONS
from tsw.plugins.words import w

COMMAND_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")


def needs_spares(config: EffectiveConfig) -> bool:
    """Whether the orchestrator's session adapter needs spare sessions to dispatch outside a
    user turn (``dispatch_window``; True for Claude Code, False for Copilot)."""
    caps = SESSIONS.get(orchestrator_adapter(config))
    return caps is None or caps.dispatch_window


def no_spare_hint() -> str:
    return (
        f"在 {w('app')} 中给主会话发一句话（例如“补充备用会话”），"
        "它会在那一轮补足备用会话并启动待启动的任务。"
    )


def tagged(command_id: str, text: str) -> str:
    """What the orchestrator receives: the tag on the first line, the user's words after it."""
    return DASHBOARD_TASK_TAG.format(command_id=command_id) + text


def available_count(
    conn: sqlite3.Connection, config: EffectiveConfig, sessions_dir: Path | None = None
) -> int:
    """The count on 「＋ 新建任务」: the spare sessions the dialog lists as available (running, not
    too old, within the target; PR #97 review). 0 when the pool cannot be read."""
    try:
        with host_words.using_config(config):
            found = inbox_mod.spare_attention(conn, config, directory=sessions_dir)
    except (TswError, sqlite3.Error, OSError):
        return 0
    return len(found[0]["available"]) if found else 0


def pool_status(
    ledger: Ledger, config: EffectiveConfig, sessions_dir: Path | None = None
) -> dict[str, Any]:
    """What the dialog shows: the pool's target, the sessions waiting and whether they run."""
    with host_words.using_config(config):
        with ledger.view() as conn:
            found = inbox_mod.spare_attention(conn, config, directory=sessions_dir)
        summary: dict[str, Any] = found[0] if found else {}
        available: list[dict[str, Any]] = list(summary.get("available") or [])
        retire: list[dict[str, Any]] = list(summary.get("retire") or [])
        return {
            "needed": needs_spares(config),
            "enabled": bool(config.get("scheduling.spare.enabled")),
            "target": int(summary.get("target") or 0),
            "available": available,
            "retire": [{"spare_id": r["spare_id"], "reason": r["reason"]} for r in retire],
            "hint": no_spare_hint(),
        }


class Requests:
    """Hands the page's 「新建任务」 requests to the orchestrator; one per Dashboard run."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._done: dict[str, dict[str, Any]] = {}

    def send(
        self,
        ledger: Ledger,
        config: EffectiveConfig,
        body: Mapping[str, Any],
        sessions_dir: Path | None = None,
    ) -> tuple[int, dict[str, Any]]:
        text, command_id = body.get("text"), body.get("command_id")
        if not isinstance(text, str) or not text.strip():
            return 400, {"ok": False, "message": "任务请求为空"}
        if len(text) > delivery.MAX_CHARS:
            return 400, {
                "ok": False,
                "message": f"请求过长（至多 {delivery.MAX_CHARS} 个字符）",
            }
        if not isinstance(command_id, str) or not COMMAND_ID.fullmatch(command_id):
            return 400, {"ok": False, "message": "缺少或无效的 command_id"}
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with host_words.using_config(config):
            with self._lock:
                seen = self._done.get(command_id)
                if seen is not None:
                    if seen["digest"] != digest:
                        return 409, {
                            "ok": False,
                            "code": "command_reused",
                            "message": "同一个 command_id 已用于另一条请求",
                        }
                    return seen["status"], {**seen["result"], "duplicate": True}
                with ledger.view() as conn:
                    main = lease.orchestrator_session(conn)
                if main is None:
                    return 409, {
                        "ok": False,
                        "code": "no_orchestrator",
                        "message": f"还没有主会话：在 {w('app')} 中打开数据目录中的会话"
                        "（主会话）后再试",
                    }
                outcome = delivery.session_inbox().deliver(
                    main, tagged(command_id, text), sessions_dir
                )
                link = {
                    "session_id": main,
                    "href": session_href(orchestrator_adapter(config), main),
                }
                if outcome.state == "written":
                    print("tsw status: 已把新建任务的请求发给主会话", flush=True)
                    status, result = 200, {"ok": True, "state": "sent", **link}
                elif outcome.state == "unknown":
                    status, result = (
                        502,
                        {
                            "ok": False,
                            "state": "unknown",
                            "code": "unknown",
                            **link,
                            "message": outcome.detail or "写入时出错，不知道消息是否到达主会话",
                        },
                    )
                elif outcome.state == delivery.UNSUPPORTED:
                    # The host cannot deliver into sessions at all: the user types it there.
                    return 409, {
                        "ok": False,
                        "code": delivery.UNSUPPORTED,
                        **link,
                        "message": outcome.detail,
                    }
                elif outcome.state == "failed":
                    return 409, {
                        "ok": False,
                        "code": "failed",
                        **link,
                        "message": outcome.detail or f"投递失败：在 {w('app')} 中打开主会话后再试",
                    }
                else:
                    # Nothing was written: the orchestrator is not running (or its inbox refused).
                    return 409, {
                        "ok": False,
                        "code": "not_running",
                        **link,
                        "message": "主会话不在运行（app 没开，或会话已关闭）："
                        f"在 {w('app')} 中打开主会话后再试",
                    }
                # Kept for the process's life, never evicted: a retry of a request that went out
                # (or may have) is never written again (PR #97 review). Small: the words' hash only.
                self._done[command_id] = {"digest": digest, "status": status, "result": result}
            if status == 200:
                # The pool as it stands, for the result. The request already went out: a failed
                # read only leaves the pool out.
                with contextlib.suppress(TswError, sqlite3.Error, OSError):
                    result = {**result, "pool": pool_status(ledger, config, sessions_dir)}
        return status, result


# The reference host's texts under their old names, for code that imported them; made when
# asked for, in the current host's words (DN049 §3.6), never when the module is imported.
_LAZY = {"NO_SPARE_HINT": no_spare_hint}


def __getattr__(name: str) -> str:
    if name in _LAZY:
        return _LAZY[name]()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
