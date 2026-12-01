"""The Dashboard's words to a session, through the data directory's host (DN006 §8.10,
CX006 §13, T371 review r9 F15): the main session (accept dialog, 「新建任务」) and a worker
(the answer to its question, :func:`deliver_to_worker`).

The accept dialog and 「新建任务」 send the user's own words to the session holding the
scheduling lease. On Claude Code that is the session's inbox pipe (:mod:`tsw.host.session_inbox`).
On Codex (``plugins.host_integration: codex``) the main session is a Codex thread: the words go
as one user turn, the way tsw runs any turn of a thread (:func:`tsw.host.codex_threads.start_turn`:
``codex exec resume``, or ``codex queue`` while the desktop app holds the thread). They carry no
``<tsw-session-message>`` marker: they are the user's words, not another session's (DN006 §8.11);
the Dashboard's own first-line marker is kept as it is. A delivery whose outcome is not known is
reported as ``unknown`` and never sent again by tsw.

Outcomes use the inbox's names: ``written`` (accepted), ``unknown``, ``not_running`` (nothing went
out), ``failed``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tsw.config import EffectiveConfig
from tsw.home import Home
from tsw.host import session_inbox
from tsw.host.codex_sessions import session_dir, worker_turn
from tsw.host.codex_threads import TurnStart, start_turn
from tsw.host.status import SESSION_COMMANDS, session_href
from tsw.ledger import Ledger
from tsw.machine.model import row_dict, task

CODEX = "codex"


@dataclass(frozen=True)
class Delivery:
    state: str  # written | unknown | not_running | failed
    detail: str | None
    link: dict[str, Any]


def is_codex(config: EffectiveConfig) -> bool:
    return config.get("plugins.host_integration") == CODEX


def link(config: EffectiveConfig, main: str) -> dict[str, Any]:
    """How the page opens the main session: the app's address on Claude Code; on Codex no
    address but the thread id and the command that opens it (as the Dashboard's session link)."""
    if is_codex(config):
        command = SESSION_COMMANDS["codex-app-server"].format(ref=main)
        return {"session_id": main, "href": None, "open": command}
    return {"session_id": main, "href": session_href("claude-app", main)}


def open_main(config: EffectiveConfig) -> str:
    """Where the user opens a main session when none holds the lease."""
    if is_codex(config):
        return "在 Codex 中打开数据目录中的线程（主会话）"
    return "在 Claude app 中打开数据目录中的会话（主会话）"


def deliver(
    home: Home,
    config: EffectiveConfig,
    main: str,
    text: str,
    sessions_dir: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Delivery:
    """Send ``text`` to the main session ``main`` once, by the configured host."""
    where = link(config, main)
    if not is_codex(config):
        outcome = session_inbox.deliver(main, text, sessions_dir)
        return Delivery(outcome.state, outcome.detail, where)
    # The main session's own thread, in its own folder, with its own settings (no overrides).
    started = start_turn(
        main,
        text,
        home_root=home.root,
        cwd=home.root,
        model=None,
        effort=None,
        sandbox="",
        approval="",
        env=dict(env if env is not None else os.environ),
    )
    return _outcome(started, "主会话", where)


def _outcome(started: TurnStart, whose: str, where: dict[str, Any]) -> Delivery:
    if started.accepted:
        return Delivery("written", None, where)
    if started.unknown:
        return Delivery(
            "unknown",
            f"没有确认{whose}的 Codex 线程收到了消息（tsw 不会自动重发）："
            f"{started.output or started.reason}",
            where,
        )
    return Delivery(
        "not_running",
        f"没能把消息交给{whose}的 Codex 线程（{started.reason}）：{started.output}".rstrip("："),
        where,
    )


def deliver_to_worker(
    ledger: Ledger,
    config: EffectiveConfig,
    session_ref: str,
    text: str,
    sessions_dir: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Delivery:
    """Send ``text`` (the user's words) to a worker's session once, by the configured host.

    On Codex the words are one turn of the worker's thread, run in its session folder with the
    worker's settings as ``session_launch`` runs it; no session-message marker (they are the
    user's own words, DN006 §8.11).
    """
    where: dict[str, Any] = {"session_id": session_ref}
    if not is_codex(config):
        outcome = session_inbox.deliver(session_ref, text, sessions_dir)
        return Delivery(outcome.state, outcome.detail, where)
    home = ledger.home
    cwd = home.root
    with ledger.view() as conn:
        found = row_dict(
            conn.execute(
                "SELECT * FROM attempts WHERE session_ref = ? ORDER BY rowid DESC LIMIT 1",
                (session_ref,),
            ).fetchone()
        )
        if found is not None:
            folder = session_dir(home, config, task(conn, str(found["task_id"])), found)
            cwd = folder if folder.is_dir() else home.root
    model, effort, sandbox, approval = worker_turn(config)
    started = start_turn(
        session_ref,
        text,
        home_root=home.root,
        cwd=cwd,
        model=model,
        effort=effort,
        sandbox=sandbox,
        approval=approval,
        env=dict(env if env is not None else os.environ),
    )
    return _outcome(started, "worker 会话", where)
