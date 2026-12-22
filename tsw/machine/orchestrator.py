# Tool inputs are untyped JSON checked field by field; unknown-type reports carry no signal.
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false
"""Orchestrator tools: planning, dispatch, attempts, pause and resume, judgment, verification,
acceptance and cancellation (DN002 §3.2, §5; DN016 §6)."""

from __future__ import annotations

import os
import shlex
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from tsw import guidance
from tsw.commands import Command, CommitContext
from tsw.config import EffectiveConfig, language_shown, resolve_repository
from tsw.errors import TswError, rejected
from tsw.events import EventDraft, digest
from tsw.home import Home, same_dir, workdir_path
from tsw.importer.resume import resume_package
from tsw.machine import guards
from tsw.machine import issue_scan as _issue_scan
from tsw.machine import session_titles as _titles
from tsw.machine import spares as _spares
from tsw.machine.base import (
    ToolEnv,
    flag,
    integer,
    items,
    mapping,
    opt_text,
    strings,
    text,
    tool,
    worker_attempt,
)
from tsw.machine.model import (
    attempt,
    current_attempt,
    dumps,
    loads,
    next_item_id,
    require_status,
    review_cycle,
    row_dict,
    task,
)
from tsw.plugins import registry
from tsw.plugins.catalog import SESSIONS, SessionCaps
from tsw.preferences import block as preference_block
from tsw.preferences import brief_lines, is_ref, supplied_problems
from tsw.review import selection
from tsw.roles import record_given, worker_instructions, worker_prompt
from tsw.tasks import TaskSpec, register, render_spec, validate_spec
from tsw.workspace import (
    Workspace,
    adopt,
    brief_section,
    current_branch,
    ensure,
    extra_brief_section,
    head_commit,
    home_skills,
    host_base,
    plan,
    spare_command,
    uncommitted,
)


def _cmd(env: ToolEnv, op: str, inp: Mapping[str, Any], build: Any) -> Command:
    return Command(
        actor=env.caller.actor(),
        input={"op": op, **inp},
        build=build,
        command_id=opt_text(inp, "command_id"),
    )


def _next_request_id(conn: sqlite3.Connection, task_id: str, prefix: str = "Q") -> str:
    return next_item_id(conn, "input_requests", "request_id", prefix, task_id)


def _decision_id(conn: sqlite3.Connection, task_id: str) -> str:
    return next_item_id(conn, "decisions", "decision_id", "D", task_id)


# ---------------------------------------------------------------------- registration and planning


@tool("task_register", "orchestrator", description="登记任务（T01）")
def task_register(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    repo = text(inp, "repo")
    extra = strings(items(inp, "extra_repos", required=False), "extra_repos")
    spec = TaskSpec(
        task_id=opt_text(inp, "task_id"),
        title=text(inp, "title"),
        repo=repo,
        kind=text(inp, "kind"),
        goal=text(inp, "goal"),
        acceptance=strings(items(inp, "acceptance"), "acceptance"),
        # DN039 §1 (T381): checked against the configuration and recorded by ID.
        extra_repos=guards.check_extra_repos(env.config, repo, extra) if extra else (),
        reviewer=selection.validate(env.config, inp.get("reviewer", {})),
        worker=guidance.validate_worker(inp.get("worker", {})),
        self_review=guards.task_self_review(inp["self_review"]) if "self_review" in inp else None,
        user_source=mapping(inp, "user_source", required=False),
    )
    return register(spec, actor=env.caller.actor(), command_id=opt_text(inp, "command_id"))


def _would_cycle(conn: sqlite3.Connection, task_id: str, deps: list[str]) -> bool:
    graph: dict[str, list[str]] = {}
    for row in conn.execute("SELECT task_id, dep_id FROM dependencies"):
        graph.setdefault(str(row["task_id"]), []).append(str(row["dep_id"]))
    graph[task_id] = deps
    seen: set[str] = set()
    stack = list(deps)
    while stack:
        node = stack.pop()
        if node == task_id:
            return True
        if node not in seen:
            seen.add(node)
            stack.extend(graph.get(node, []))
    return False


@tool("task_plan", "orchestrator", description="规划任务（T03 / T04）")
def task_plan(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    deps_in = items(inp, "dependencies", required=False)
    resources = strings(items(inp, "resources", required=False), "resources")
    reason = text(inp, "reason")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        require_status(row, "intake")
        repo = guards.g_plan(row, env.config)
        pending = ctx.conn.execute(
            "SELECT request_id FROM input_requests WHERE task_id = ? AND status = 'pending'",
            (task_id,),
        ).fetchall()
        if pending:
            raise rejected(
                "仍有待澄清的问题", reason="pending_questions", requests=[r[0] for r in pending]
            )
        deps: list[dict[str, Any]] = []
        for dep in deps_in:
            if not isinstance(dep, dict) or not isinstance(dep.get("task_id"), str):
                raise rejected(
                    "依赖格式应为 {task_id, reason}", reason="invalid_input", field="dependencies"
                )
            dep_id = str(dep["task_id"])
            if dep_id == task_id:
                raise rejected("任务不能依赖自己", reason="dependency_self")
            if any(existing["task_id"] == dep_id for existing in deps):
                raise rejected("依赖重复", reason="dependency_duplicate", dep_id=dep_id)
            upstream = task(ctx.conn, dep_id)
            deps.append(
                {
                    "task_id": dep_id,
                    "bound_revision": int(upstream["revision"]),
                    "kind": str(dep.get("kind") or "explicit"),
                    "reason": str(dep.get("reason") or ""),
                }
            )
        if _would_cycle(ctx.conn, task_id, [d["task_id"] for d in deps]):
            raise rejected("依赖形成环", reason="dependency_cycle")
        # Evaluate G-DEP against the new dependency set.
        satisfied = True
        for dep in deps:
            upstream = task(ctx.conn, dep["task_id"])
            if not (
                upstream["status"] in ("done", "accepted")
                or (upstream["status"] == "archived" and upstream["previous_status"] == "accepted")
            ) or int(upstream["stale"]):
                satisfied = False
        return [
            EventDraft(
                type="task.planned",
                task_id=task_id,
                revision=int(row["revision"]),
                data={
                    "transition": "T04" if satisfied else "T03",
                    "dependencies": deps,
                    "resources": resources,
                    "repo": repo,
                    "reason": reason,
                },
            )
        ]

    return _cmd(env, "task_plan", inp, build)


@tool("intake_question", "orchestrator", description="受理时向用户提问（T02）")
def intake_question(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    question = text(inp, "question")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        require_status(row, "intake")
        return [
            EventDraft(
                type="input.requested",
                task_id=task_id,
                revision=int(row["revision"]),
                data={
                    "transition": "T02",
                    "request_id": _next_request_id(ctx.conn, task_id),
                    "kind": "intake",
                    "question": question,
                    "binding": {"revision": int(row["revision"])},
                },
            )
        ]

    return _cmd(env, "intake_question", inp, build)


def _pending_request(conn: sqlite3.Connection, task_id: str, request_id: str) -> dict[str, Any]:
    found = row_dict(
        conn.execute(
            "SELECT * FROM input_requests WHERE request_id = ? AND task_id = ?",
            (request_id, task_id),
        ).fetchone()
    )
    if found is None:
        raise rejected("输入请求不存在", reason="request_not_found", request_id=request_id)
    return found


@tool("input_resolve", "orchestrator", description="记录用户答复（T02 / T12）")
def input_resolve(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    request_id = text(inp, "request_id")
    answer = text(inp, "answer")
    source_in = mapping(inp, "user_source")
    extend = int(inp.get("extend_rounds") or 0)

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        request = _pending_request(ctx.conn, task_id, request_id)
        source = guards.g_user(
            source_in, task_id=task_id, revision=int(row["revision"]), kind="answer"
        )
        if source.get("request_id") != request_id:
            raise rejected(
                "用户答复的来源指向别的请求",
                reason="g_user",
                request_id=request_id,
                source_request=source.get("request_id"),
            )
        if request["kind"] == "in_session" and source["channel"] == "in-session":
            # Answers in the worker's session are recorded by the worker with user_answer,
            # citing the message the hook recorded (DN016 §2), whatever the request's state.
            raise rejected("worker 会话中的答复由 worker 用 user_answer 登记", reason="g_user")
        if request["status"] != "pending":
            return [
                EventDraft(
                    type="input.late_response",
                    task_id=task_id,
                    revision=int(row["revision"]),
                    data={"request_id": request_id, "source": source, "answer": answer},
                )
            ]
        binding = loads(request["binding"], {})
        data: dict[str, Any] = {
            "request_id": request_id,
            "source": source,
            "answer": answer,
            "answered_revision": int(row["revision"]),
        }
        drafts: list[EventDraft] = []
        if request["kind"] == "intake":
            require_status(row, "intake")
            data["transition"] = "T02"
        elif request["kind"] in ("escalation", "in_session"):
            require_status(row, "waiting_user")
            attempt_row = current_attempt(ctx.conn, task_id)
            # A pending question outlives a requirement change made while it waits (DN034
            # §1, T292): only another attempt or session makes the answer late.
            if (
                attempt_row is None
                or binding.get("attempt") != attempt_row["attempt"]
                or binding.get("generation") != int(attempt_row["generation"])
            ):
                return [
                    EventDraft(
                        type="input.late_response",
                        task_id=task_id,
                        revision=int(row["revision"]),
                        data={"request_id": request_id, "source": source, "answer": answer},
                    )
                ]
            data.update(
                transition="T12",
                # The requirement changed while waiting: old reviews are void, start a new cycle.
                new_cycle=row["waiting_revision"] is not None
                and int(row["waiting_revision"]) != int(row["revision"]),
                resume_substate=binding.get("substate") or "executing",
                resolves=binding.get("judgments", []),
            )
            if extend:
                # T12 across revisions opens a new cycle; the extension belongs to that cycle.
                cycle = int(row["cycle"]) + (1 if data["new_cycle"] else 0)
                drafts.append(
                    EventDraft(
                        type="review.budget_extended",
                        task_id=task_id,
                        revision=int(row["revision"]),
                        data={
                            "attempt": attempt_row["attempt"],
                            "cycle": cycle,
                            "rounds": extend,
                            "source_kind": "user",
                            "user_source": source,
                        },
                    )
                )
        elif request["kind"] == "imported":
            # A question the source system was still waiting on: record the answer; the task
            # moves on through its own transitions (resume, dispatch) afterwards.
            data["imported"] = True
        else:
            raise rejected("该请求需要专门的工具处理", reason="request_kind", kind=request["kind"])
        return [
            EventDraft(
                type="input.resolved", task_id=task_id, revision=int(row["revision"]), data=data
            ),
            *drafts,
        ]

    return _cmd(env, "input_resolve", inp, build)


def requirement_change_event(
    ctx: CommitContext,
    config: EffectiveConfig,
    row: Mapping[str, Any],
    *,
    goal: str,
    acceptance: list[str],
    source: Mapping[str, Any],
    transition: str | None,
    extra: Mapping[str, Any] | None = None,
    tell_session: bool = True,
    extra_repos: list[str] | None = None,
    reviewer: dict[str, str] | None = None,
    worker: dict[str, str] | None = None,
    self_review: str | None = None,
) -> EventDraft:
    """``task.requirement_changed`` at revision+1 (DN034 §1): the task card and the brief of
    the task's current session are rewritten in the same event. Used by the orchestrator's
    ``task_update`` and by the worker's ``requirement_change`` (DN034 §2).

    ``extra_repos``, given only by the orchestrator, is the task's new list of extra
    repositories (DN039 §1): a worktree is made for each one added while the task's session
    has a brief, before anything is recorded."""
    task_id = str(row["task_id"])
    revision = int(row["revision"]) + 1
    before = guards.extra_repo_ids(row)
    repos_now = before if extra_repos is None else extra_repos
    spec = TaskSpec(
        title=str(row["title"]),
        repo=str(row["repo"]),
        kind=str(row["kind"]),
        goal=goal,
        acceptance=acceptance,
        task_id=task_id,
        extra_repos=repos_now,
    )
    validate_spec(spec)
    data: dict[str, Any] = {
        "revision": revision,
        "goal": goal,
        "acceptance": acceptance,
        "user_source": dict(source),
        # The requests the change makes void (DN034 §1, T292): a question the user is
        # waiting on stays open, whatever changed; an intake question or a stale request does
        # not. Events before T292 have no such list and closed every pending request.
        "superseded_requests": []
        if row["status"] == "waiting_user"
        else [
            str(r["request_id"])
            for r in ctx.conn.execute(
                "SELECT request_id FROM input_requests WHERE task_id = ? AND status = 'pending' "
                "ORDER BY rowid",
                (task_id,),
            )
        ],
        **(extra or {}),
    }
    if extra_repos is not None:
        data["extra_repos"] = extra_repos
        data["previous_extra_repos"] = before
    if reviewer is not None:
        data["reviewer"] = reviewer
        data["previous_reviewer"] = selection.overrides(row)
    if worker is not None:
        data["worker"] = worker
        data["previous_worker"] = guidance.worker_overrides(row)
    if self_review is not None:
        data["self_review"] = None if self_review == "inherit" else self_review
        data["previous_self_review"] = row["self_review"]
    current = current_attempt(ctx.conn, task_id)
    # A session prestarted before briefs were written at prestart has none yet: it gets one.
    unwritten = (
        current is not None
        and not current["brief_path"]
        and current["purpose"] == "prestart"
        and current["phase"] in ("starting", "standby")
    )
    if current is not None and (
        unwritten or (current["brief_path"] and current["phase"] not in ("replaced", "closed"))
    ):
        # DN034 §1: the brief of the task's session (prestarted, being dispatched or at
        # work) is brought to the new revision; the orchestrator tells a session that has
        # one, and dispatch rewrites it again from the latest revision.
        attempt_id = str(current["attempt"])
        path = str(current["brief_path"] or _brief_path(task_id, attempt_id))
        read_set = _read_set(ctx.conn, task_id) if unwritten else loads(current["read_set"], [])
        workdir = str(current["workdir"] or f"work/{task_id}/{attempt_id}")
        updated = {
            **row,
            "revision": revision,
            "goal": goal,
            "acceptance": dumps(acceptance),
            "extra_repos": dumps(repos_now),
            "reviewer": dumps(reviewer) if reviewer is not None else row["reviewer"],
            "worker": dumps(worker) if worker is not None else row["worker"],
            "self_review": data.get("self_review", row["self_review"]),
        }
        made = [
            ensure(ws)
            for repo in repos_now
            if repo not in before
            and (ws := _plan(ctx, config, updated, attempt_id, workdir, repo=repo)) is not None
            and ws.worktree is not None
        ]
        if made:
            data["extra_worktrees"] = made
        brief = _brief(ctx, updated, attempt_id, workdir, read_set, config, attempt_row=current)
        ctx.storage.put_artifact(path, brief.encode("utf-8"))
        data["brief"] = {
            "attempt": current["attempt"],
            "revision": revision,
            "path": path,
            **({"read_set": read_set} if unwritten else {}),
            # The session the orchestrator tells about the new brief, if it has one; a worker
            # recording the change itself is that session (DN034 §2).
            **(
                {"session_ref": current["session_ref"]}
                if tell_session
                and current["session_ref"]
                and current["phase"] in ("standby", "live", "stopped")
                else {}
            ),
        }
    # The task card is written once nothing that may refuse the change is left: a worktree that
    # cannot be made must not leave the card ahead of the ledger (PR #112 review).
    body = render_spec(task_id, spec) + f"\n（revision {revision}）\n"
    data["spec_sha256"] = ctx.storage.put_artifact(str(row["spec_path"]), body.encode("utf-8"))
    if transition:
        data["transition"] = transition
    return EventDraft(
        type="task.requirement_changed", task_id=task_id, revision=revision, data=data
    )


@tool("task_update", "orchestrator", sync_after=True, description="用户修改需求（revision+1）")
def task_update(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    goal = text(inp, "goal")
    acceptance = strings(items(inp, "acceptance"), "acceptance")
    mode = guards.task_self_review(inp["self_review"]) if "self_review" in inp else None
    source_in = mapping(inp, "user_source", required=mode is None)
    repos_given = "extra_repos" in inp and inp["extra_repos"] is not None
    repos_in = strings(items(inp, "extra_repos", required=False), "extra_repos")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        repos = (
            guards.check_extra_repos(env.config, str(row["repo"]), repos_in)
            if repos_given
            else None
        )
        if row["status"] in ("accepted", "cancelled", "archived"):
            raise rejected(
                "已验收、取消或归档的任务不接受修改，请新建关联任务", reason="invalid_state"
            )
        revision = int(row["revision"])
        source = (
            guards.authorize_self_review(ctx.conn, source_in, task_id, revision, mode)
            if mode is not None
            else guards.g_user(source_in, task_id=task_id, revision=revision, kind="change")
        )
        transition = {"verifying": "T17", "done": "T23"}.get(str(row["status"]))
        return [
            requirement_change_event(
                ctx,
                env.config,
                row,
                goal=goal,
                acceptance=acceptance,
                source=source,
                transition=transition,
                extra_repos=repos,
                self_review=mode,
                reviewer=selection.validate(env.config, inp["reviewer"])
                if "reviewer" in inp
                else None,
                worker=guidance.validate_worker(inp["worker"]) if "worker" in inp else None,
            )
        ]

    return _cmd(env, "task_update", inp, build)


@tool("dependency_rebind", "orchestrator", description="依赖重新绑定到上游新 revision")
def dependency_rebind(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    dep_id = text(inp, "dep_id")
    scope = text(inp, "revalidate_scope")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        dep = ctx.conn.execute(
            "SELECT * FROM dependencies WHERE task_id = ? AND dep_id = ?", (task_id, dep_id)
        ).fetchone()
        if dep is None:
            raise rejected("没有这个依赖", reason="dependency_not_found")
        upstream = task(ctx.conn, dep_id)
        if int(upstream["revision"]) == int(dep["bound_revision"]):
            raise rejected("依赖已绑定到当前 revision", reason="already_bound")
        return [
            EventDraft(
                type="dependency.rebound",
                task_id=task_id,
                revision=int(row["revision"]),
                data={
                    "dep_id": dep_id,
                    "revision": int(upstream["revision"]),
                    "revalidate_scope": scope,
                },
            )
        ]

    return _cmd(env, "dependency_rebind", inp, build)


@tool("stale_keep", "orchestrator", sync_after=True, description="用户决定保留 stale 成果")
def stale_keep(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    source_in = mapping(inp, "user_source")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        if not int(row["stale"]):
            raise rejected("任务没有 stale 标记", reason="not_stale")
        source = guards.g_user(
            source_in, task_id=task_id, revision=int(row["revision"]), kind="keep"
        )
        return [
            EventDraft(
                type="dependency.stale_cleared",
                task_id=task_id,
                revision=int(row["revision"]),
                data={
                    "user_source": source,
                    "acknowledged": guards.dependency_problems(
                        ctx.conn, task_id, guards.invalidated(ctx.conn)
                    ),
                },
            )
        ]

    return _cmd(env, "stale_keep", inp, build)


# ---------------------------------------------------------------------- dispatch and attempts


def _delivery_line(config: EffectiveConfig, row: Mapping[str, Any]) -> str:
    """How the work leaves the worker (DN002 §3.6, G-SUBMIT; decision 0003)."""
    repo = resolve_repository(config, str(row["repo"]))
    delivery = guards.repo_delivery(config, repo)
    yes = {True: "是", False: "否"}
    merge = (
        "worker 在门禁、评审与意见都解决后自行合并；等主分支上合并提交的 CI 通过（失败时在本任务内"
        "修复或 revert），提交时附 CI 运行链接（任务书或仓库 AGENTS.md 另有规定时从其规定，提交时"
        "说明）"
        if guards.merge_authorized(config, row)
        else "worker 不合并"
    )
    extras = guards.extra_repo_ids(row)
    which = f"（主仓库 {row['repo']}）" if extras else ""
    lines = (
        f"- 交付{which}：推送 {yes[bool(delivery.get('push'))]}；"
        f"开 PR {yes[bool(delivery.get('create_pr'))]}；合并：{merge}\n"
    )
    for extra in extras:
        # Each extra repository by its own authorization (DN039 §1, T381).
        own = guards.repo_delivery(config, extra)
        extra_merge = (
            "worker 在该仓库的门禁、评审与意见都解决后自行合并（自评审同时评审该仓库，"
            "合并的 PR head 须是最后一轮评审记下的该仓库 HEAD），"
            "等该仓库主分支上合并提交的 CI 通过，提交时写进 `extra_merges`"
            if own.get("merge")
            else "worker 不合并，报告写明 PR 由谁合并"
        )
        lines += (
            f"- 交付（附加仓库 {extra}）：推送 {yes[bool(own.get('push'))]}；"
            f"开 PR {yes[bool(own.get('create_pr'))]}；合并：{extra_merge}\n"
        )
    return (
        lines
        + "- live：仓库规则要求的 live 场景在最终 head 上运行；需要在合并后的主分支上才能验证的"
        "（例如要更新插件或重新生成宿主文件才生效的改动），合并后运行；不能运行的在提交与报告中"
        "写明原因\n"
    )


def _language_line(config: EffectiveConfig) -> str:
    """The language the worker talks to the user in: the user's preference, ``control.language``
    (DN003 §3.5a). Empty when it is not set."""
    tag = str(config.get("control.language", "") or "").strip()
    if not tag:
        return ""
    return (
        "- 语言：与用户交流（会话中的答复与提问、`ask_user` 的问题、报告）使用 "
        f"{language_shown(tag)}（配置 `control.language`）\n"
    )


def _self_review_line(config: EffectiveConfig, row: Mapping[str, Any]) -> str:
    """Whether the worker reviews its work before submitting (DN004 §9)."""
    review = selection.self_review(config, row)
    source = review["source"]
    choice = selection.describe(config, row)
    fields = "、".join(
        f"{key} `{choice[key]}`（{'任务指定' if key in choice['override'] else '全局默认'}）"
        for key in selection.FIELDS
    )
    if review["mode"] == "off":
        return (
            f"- 自评审：关闭（`{source}`）：不运行 `review_run`，成果就绪后直接 `submit`"
            f"；未启用的评审器：{fields}\n"
        )
    return f"- 自评审：开启（`{source}`）；评审器：{fields}；全局默认以开轮时为准\n"


def _brief(  # noqa: PLR0917 - the brief is rendered from exactly these inputs
    ctx: CommitContext,
    row: Mapping[str, Any],
    attempt_id: str,
    workdir: str,
    read_set: list[str],
    config: EffectiveConfig,
    spare: tuple[str, str] | None = None,
    attempt_row: Mapping[str, Any] | None = None,
) -> str:
    acceptance = "\n".join(f"- {item}" for item in loads(row["acceptance"], []))
    tasks = [name for name in read_set if not is_ref(name)]
    preferences = [name for name in read_set if is_ref(name)]
    ws = _plan(ctx, config, row, attempt_id, workdir)
    # Where the data directory's host renders its skills (DN049 §3.5).
    skills_root = registry.configured_host(config).skills_dir(ctx.home)
    gh_skill = skills_root / "gh-account" / "SKILL.md"
    caps = _worker_caps(config)
    host_made = (
        # What the brief says; attempt_start alone refuses a takeover (a running attempt's
        # brief is rewritten on a requirement change, whatever became of the earlier one).
        _host_create(ctx, config, row, ws, attempt_id, check=False)
        if ws is not None
        and ws.worktree is not None
        and caps is not None
        and caps.host_worktree
        and not caps.open_existing_dir
        else None
    )
    repository = (
        brief_section(
            ws,
            home_skills(ctx.home, skills_root) if ws.worktree else [],
            workdir,
            gh_skill=gh_skill if gh_skill.is_file() else None,
            spare=spare,
            skills_dir=skills_root.relative_to(ctx.home.root).as_posix() + "/",
            host_made=host_made,
        )
        if ws
        else ""
    )
    if spare is not None and not ws:
        repository = _spare_section(spare)
    # The task's extra repositories (DN039 §1, T381), each under its own authorization.
    extras = _extra_plans(ctx, config, row, attempt_id, workdir)
    if extras and not repository:
        repository = "## 仓库与 worktree\n\n"
    for extra in extras:
        repository += extra_brief_section(
            extra,
            guards.repo_delivery(config, extra.repo_id),
            gh_skill=gh_skill if gh_skill.is_file() else None,
        )
    named = guards.extra_repo_ids(row)
    also = f"- 附加仓库：{'、'.join(named)}\n" if named else ""
    return (
        f"# 任务书 {row['task_id']} {attempt_id}\n\n"
        f"- 标题：{row['title']}\n- 仓库：{row['repo']}\n{also}- revision：{row['revision']}\n"
        f"- 执行目录：{workdir}\n- 授权读取集合：{', '.join(tasks)}\n"
        + _language_line(config)
        + _delivery_line(config, row)
        + _self_review_line(config, row)
        # Read from the ledger each time a brief is written, so a preference recorded, replaced
        # or revoked since the goal was written shows here at once (DN044 §1.1).
        + brief_lines(ctx.conn, str(row["repo"]), str(row["goal"]), preferences)
        + "\n"
        + repository
        + _issue_scan.brief_issue_section(ctx.conn, str(row["task_id"]), config)
        + guidance.brief_sections(ctx.home, config, row, attempt_row)
        + f"## 目标\n\n{row['goal']}\n\n## 验收\n\n{acceptance}\n"
    ) + resume_package(ctx.conn, str(row["task_id"]))


def _plan(
    ctx: CommitContext,
    config: EffectiveConfig,
    row: Mapping[str, Any],
    attempt_id: str,
    workdir: str,
    *,
    repo: str | None = None,
) -> Workspace | None:
    """The task's workspace, keeping the worktree of an attempt whose directory this one takes
    over (DN002 §5.4): the brief and attempt_start decide the branch the same way. ``repo``
    names one of the task's extra repositories (DN039 §1) instead of its own."""
    takeover = _taken_over(ctx, str(row["task_id"]), attempt_id, workdir)
    return plan(ctx.home, config, row, attempt_id, workdir, takeover=takeover, extra_repo=repo)


def _extra_plans(
    ctx: CommitContext,
    config: EffectiveConfig,
    row: Mapping[str, Any],
    attempt_id: str,
    workdir: str,
) -> list[Workspace]:
    """The workspaces of the task's extra repositories (DN039 §1), in the task's order."""
    found: list[Workspace] = []
    for repo in guards.extra_repo_ids(row):
        ws = _plan(ctx, config, row, attempt_id, workdir, repo=repo)
        if ws is not None:
            found.append(ws)
    return found


def _ensure_extras(
    ctx: CommitContext,
    config: EffectiveConfig,
    row: Mapping[str, Any],
    attempt_id: str,
    workdir: str,
) -> list[dict[str, Any]]:
    """Make the worktrees of the task's extra repositories that have a local checkout
    (DN039 §1); a failure refuses the command before anything is recorded."""
    return [ensure(ws) for ws in _extra_plans(ctx, config, row, attempt_id, workdir) if ws.worktree]


def _attempt_number(attempt_id: str) -> int:
    digits = attempt_id[1:] if attempt_id[:1] == "a" else ""
    return int(digits) if digits.isdigit() else 0


def _taken_over(ctx: CommitContext, task_id: str, attempt_id: str, workdir: str) -> str | None:
    """The earlier attempt of the task whose execution directory ``attempt_id`` takes over
    (DN002 §5.4): the latest replaced or closed one that recorded ``workdir``. None when no
    such attempt did, or when any other attempt (another task's, or one of this task still
    in use) recorded it too."""
    number = _attempt_number(attempt_id)
    found: tuple[int, str] | None = None
    for other in ctx.conn.execute(
        "SELECT task_id, attempt, phase, workdir FROM attempts WHERE workdir IS NOT NULL"
    ):
        if str(other["task_id"]) == task_id and str(other["attempt"]) == attempt_id:
            continue
        if not _same_place(ctx.home, str(other["workdir"]), workdir):
            continue
        other_number = _attempt_number(str(other["attempt"]))
        if (
            str(other["task_id"]) != task_id
            or other["phase"] not in ("replaced", "closed")
            or other_number >= number
        ):
            return None
        if found is None or other_number > found[0]:
            found = (other_number, str(other["attempt"]))
    return found[1] if found else None


def _same_place(home: Home, a: str, b: str) -> bool:
    """Whether two recorded execution directories are the same directory: as written, or once
    links and junctions are resolved (an alias must not hide another task's use, PR #88)."""
    if same_dir(home, a, b):
        return True

    def real(value: str) -> str:
        return os.path.normcase(os.path.realpath(workdir_path(home, value)))

    return real(a) == real(b)


def _inherited_workdir(conn: sqlite3.Connection, task_id: str, attempt_id: str) -> str | None:
    """The directory ``attempt_id`` takes over by default (DN002 §5.4): that of the task's
    attempt before it, when that one is replaced or closed. Every generation of the new attempt
    gets the same answer, so a prestart retried after a generation that was not created stays in
    the directory taken over."""
    number = _attempt_number(attempt_id)
    before = [
        row
        for row in conn.execute(
            "SELECT attempt, phase, workdir FROM attempts WHERE task_id = ?", (task_id,)
        )
        if _attempt_number(str(row["attempt"])) < number
    ]
    if not before:
        return None
    last = max(before, key=lambda row: _attempt_number(str(row["attempt"])))
    if last["phase"] in ("replaced", "closed") and last["workdir"]:
        return str(last["workdir"])
    return None


def _brief_path(task_id: str, attempt_id: str) -> str:
    return f"runs/{task_id}/{attempt_id}/brief.md"


def _check_preference_reads(
    conn: sqlite3.Connection, row: Mapping[str, Any], extra: Sequence[str]
) -> None:
    """Preference numbers in the read set (DN044 §1.1) must exist and be in force for the task's
    repository: the brief names them as applying to the task."""
    problems = supplied_problems(conn, str(row["repo"]), [n for n in extra if is_ref(n)])
    if problems:
        raise rejected(
            "read_set 中的偏好不能补充给本任务",
            reason="invalid_input",
            field="read_set",
            problems=problems,
        )


def _read_set(conn: sqlite3.Connection, task_id: str, extra: Sequence[str] = ()) -> list[str]:
    """The task itself, its dependencies and any extra tasks or preferences the orchestrator
    adds (DN044 §1.1, DN043 §3.2)."""
    deps = [
        str(r["dep_id"])
        for r in conn.execute("SELECT dep_id FROM dependencies WHERE task_id = ?", (task_id,))
    ]
    return sorted({task_id, *deps, *extra})


# Characters of a template the caller forgot to fill in (``work/T002/{attempt}``,
# ``work/<任务>/<attempt>``): such a directory would be created and the worktree put in it (T338).
PLACEHOLDER_CHARS = "{}<>"


def workdir_input(inp: Mapping[str, Any]) -> str | None:
    """The execution directory the orchestrator gave, if any; never an unfilled placeholder."""
    value = opt_text(inp, "workdir")
    if value is not None and not value.strip():
        value = None
    if value is not None and any(c in value for c in PLACEHOLDER_CHARS):
        raise rejected(
            "执行目录含未替换的占位符；不给 workdir 时为 work/<任务>/<attempt>",
            reason="invalid_input",
            field="workdir",
            workdir=value,
        )
    return value


@tool("task_dispatch", "orchestrator", description="派发任务（T07，R-ATTEMPT）")
def task_dispatch(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    given_workdir = workdir_input(inp)
    branch = opt_text(inp, "branch")
    user_turn = flag(inp, "user_turn")
    # The session will be a spare one claimed by attempt_start (DN038): no session is
    # created, so a turn that is not the user's may dispatch.
    spare = flag(inp, "spare")
    extra_reads = strings(items(inp, "read_set", required=False), "read_set")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        require_status(row, "ready")
        guards.g_slot(ctx.conn, env.config)
        guards.g_cap(ctx.conn, env.config, row)
        resources = loads(row["resources"], [])
        guards.g_res(ctx.conn, task_id, resources)
        guards.g_dep(ctx.conn, task_id)
        previous = current_attempt(ctx.conn, task_id)
        caller = env.caller.session_id
        if previous is None or previous["phase"] in ("replaced", "closed"):
            number = int(row["attempt_count"]) + 1
            attempt_id, mode = f"a{number}", "new"
        elif previous["phase"] == "planned":
            attempt_id, mode = str(previous["attempt"]), "reuse_planned"
        elif previous["phase"] == "starting":
            raise rejected("会话创建结果未知，先按会话名对账", reason="reconcile_first")
        elif previous["phase"] in ("standby", "live", "stopped"):
            if not guards.controls(ctx.conn, previous, caller):
                raise rejected(
                    "原会话由其他主会话启动，核实停止后记为 replaced 再派发",
                    reason="attempt_uncontrollable",
                    attempt=previous["attempt"],
                )
            attempt_id = str(previous["attempt"])
            mode = "standby" if previous["phase"] == "standby" else "continue"
            if (
                given_workdir
                and previous["workdir"]
                and not same_dir(ctx.home, given_workdir, str(previous["workdir"]))
            ):
                raise rejected(
                    "已有会话在另一个执行目录中，派发要沿用该目录",
                    reason="workdir_mismatch",
                    workdir=previous["workdir"],
                )
        else:
            raise rejected("未知的 attempt 阶段", reason="invalid_attempt", phase=previous["phase"])
        if mode in ("new", "reuse_planned"):
            if spare:
                _spare_dispatch(ctx.conn, env.config, row, user_turn, ctx.now)
            else:
                guards.g_window(env.config, user_turn)
        # Not given: the same attempt keeps the directory it recorded (standby, continued, a
        # planned one reused); a new attempt takes over the directory of the replaced or closed
        # one, with its worktree and branch as they are (DN002 §5.4, CC006 §3.3); the default
        # otherwise.
        same = previous is not None and mode != "new"
        kept_dir = (
            previous["workdir"]
            if same and previous is not None
            else _inherited_workdir(ctx.conn, task_id, attempt_id)
        )
        workdir = given_workdir or (str(kept_dir) if kept_dir else f"work/{task_id}/{attempt_id}")
        # A session dispatched again keeps the preferences added for it before: only new ones
        # are checked, and the brief checks every one kept, so a revoked one says so (PR #52).
        kept = (
            [str(n) for n in loads(previous["read_set"], []) if is_ref(str(n))]
            if previous is not None and mode != "new"
            else []
        )
        _check_preference_reads(ctx.conn, row, [n for n in extra_reads if n not in kept])
        read_set = _read_set(ctx.conn, task_id, [*extra_reads, *kept])
        brief_path = _brief_path(task_id, attempt_id)
        ctx.storage.put_artifact(
            brief_path,
            _brief(
                ctx,
                row,
                attempt_id,
                workdir,
                read_set,
                env.config,
                attempt_row=previous if mode in ("standby", "continue") else None,
            ).encode("utf-8"),
        )
        return [
            EventDraft(
                type="task.dispatch_started",
                task_id=task_id,
                revision=int(row["revision"]),
                attempt=attempt_id,
                data={
                    "transition": "T07",
                    "attempt": attempt_id,
                    "attempt_mode": mode,
                    "workdir": workdir,
                    "branch": branch,
                    "brief_path": brief_path,
                    "brief_revision": int(row["revision"]),
                    "read_set": read_set,
                    "resources": resources,
                    "config_digest": digest(env.config.values),
                },
            )
        ]

    return _cmd(env, "task_dispatch", inp, build)


def _spare_matches_worker(spare_row: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """Whether a spare session matches a task's explicit ``worker.model`` override (DN051 §2)."""
    wanted = guidance.worker_overrides(row).get("model")
    if not wanted:
        return True
    actual = spare_row.get("model")
    return isinstance(actual, str) and actual.strip() == wanted


def _spare_dispatch(
    conn: sqlite3.Connection,
    config: EffectiveConfig,
    row: Mapping[str, Any],
    user_turn: bool,
    now: str,
) -> None:
    """A dispatch to be given to a spare session (DN038): only where no session can be
    created, with the pool on and a spare session waiting."""
    if user_turn:
        raise rejected("用户本人的 turn 中直接新建会话，不用备用会话", reason="spare_in_user_turn")
    if not config.get("scheduling.spare.enabled"):
        raise rejected("配置关闭了备用会话池（scheduling.spare.enabled）", reason="spare_disabled")
    usable = _spares.usable(conn, config, now)
    if not usable:
        raise _no_spare()
    wanted = guidance.worker_overrides(row).get("model")
    if wanted and not any(_spare_matches_worker(r, row) for r in usable):
        raise _no_spare(wanted_model=wanted)


def _no_spare(**details: Any) -> TswError:
    """No spare session a claim may take; names those waiting for the main session's check
    (DN038, T380): checked, they may be claimed."""
    waiting = _spares.unverified()
    if waiting:
        return rejected(
            "没有可用的备用会话：进程不在的备用会话还没有核对（attention.spares.verify），"
            "先 get_session 再 spare_check",
            reason="no_spare",
            unverified=waiting,
            **details,
        )
    return rejected("没有可用的备用会话", reason="no_spare", **details)


def _require_current_brief(row: Mapping[str, Any], attempt_row: Mapping[str, Any]) -> None:
    if attempt_row["brief_revision"] is not None and int(attempt_row["brief_revision"]) != int(
        row["revision"]
    ):
        raise rejected(
            "任务书不是当前 revision，先更新任务书",
            reason="brief_outdated",
            brief_revision=attempt_row["brief_revision"],
            revision=row["revision"],
        )


def _session_name(env: ToolEnv, task_id: str, attempt_id: str, generation: int) -> str:
    pattern = str(env.config.get("sessions.name_pattern"))
    return pattern.format(
        task_id_lower=task_id.lower(), attempt=attempt_id, generation=generation, task_id=task_id
    )


def _ensure_dir(home: Home, recorded: str) -> None:
    """Create the execution directory a session is about to be created in, if it is missing."""
    path = workdir_path(home, recorded)
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise rejected(
            "无法创建执行目录", reason="workdir_unavailable", workdir=recorded, error=str(exc)
        ) from exc


def _spare_section(spare: tuple[str, str]) -> str:
    """The brief's line on where a claimed spare session works (DN038), no repository."""
    sid, target = spare
    return (
        "## 会话目录\n\n"
        f"- 会话目录：`{target}`：本任务由备用会话 {sid} 认领，会话自己建好这个目录后移到这里"
        "（DN038）。报告草稿与其他产物写在执行目录（会话目录的上级）。\n\n"
    )


def _sync_dispatched_brief(
    ctx: CommitContext,
    config: EffectiveConfig,
    row: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    spare: tuple[str, str] | None = None,
    attempt_row: Mapping[str, Any] | None = None,
) -> None:
    """Bring the brief task_dispatch wrote up to the worktree the session is about to start in.

    Which branch a taken-over worktree keeps is read from the worktree (CC006 §3.3); it can
    differ from what the brief says when the worktree changed between dispatch and this start
    (a start refused for a detached HEAD, retried after the branch was checked out again). The
    brief is rewritten, at its own revision, only when it differs.
    """
    path = current["brief_path"]
    if not path or int(current["brief_revision"] or 0) != int(row["revision"]):
        return
    attempt_id = str(current["attempt"])
    workdir = str(current["workdir"] or f"work/{row['task_id']}/{attempt_id}")
    read_set = [str(n) for n in loads(current["read_set"], [])]
    brief = _brief(
        ctx,
        row,
        attempt_id,
        workdir,
        read_set,
        config,
        spare=spare,
        attempt_row=attempt_row if attempt_row is not None else current,
    )
    try:
        old = ctx.storage.read_artifact(str(path)).decode("utf-8")
    except OSError:
        old = ""
    if brief != old:
        ctx.storage.put_artifact(str(path), brief.encode("utf-8"))


def _worker_caps(config: EffectiveConfig) -> SessionCaps | None:
    return SESSIONS.get(str(config.get("roles.worker.session")))


def _binding(task_id: str, attempt_id: str, generation: int, now: str) -> str:
    """A one-time mark that ties a session to the attempt it was created for (DN049 §3.3). Not a
    secret: it only says which attempt a session that names it was created for."""
    salt = digest({"task": task_id, "attempt": attempt_id, "generation": generation, "at": now})
    return f"tsw-{task_id}-{attempt_id}-g{generation}-{salt[:8]}".lower()


def _host_create(
    ctx: CommitContext,
    config: EffectiveConfig,
    row: Mapping[str, Any],
    ws: Workspace,
    attempt_id: str,
    *,
    check: bool = True,
) -> dict[str, Any]:
    """What the main session needs to have the host make the worktree (DN049 §3.2 item 1): the
    repository, its project in the host, the base and the branch name tsw suggests. A new
    attempt taking over a replaced or closed one bases on that one's branch, after checking it
    has nothing uncommitted (item 4)."""
    repositories: dict[str, Any] = config.get("repositories", {}) or {}
    project = (repositories.get(ws.repo_id) or {}).get("host_project")
    if not project:
        raise rejected(
            f"仓库 {ws.repo_id} 还没有在宿主中登记为项目：先登记，再用 config_change 写入 "
            f"repositories.{ws.repo_id}.host_project",
            reason="host_project_missing",
            repo=ws.repo_id,
        )
    earlier = _adopted_before(ctx.conn, str(row["task_id"]), attempt_id, ws.repo_id)
    # Only a worktree still there is taken over: a host that deletes it on archiving leaves the
    # branch, not the folder (DN049 §3.2 item 4).
    path = Path(str(earlier["path"])) if earlier is not None else None
    if earlier is not None and path is not None and path.is_dir():
        dirty = uncommitted(path) if check else []
        if dirty:
            raise rejected(
                f"上一个 attempt 的 worktree {path} 有未提交的改动，新的 worktree 不会带上它们："
                "请用户决定提交成 WIP、放弃或手工处理",
                reason="takeover_uncommitted",
                attempt=earlier["attempt"],
                path=str(path),
                changes=dirty[:50],
            )
        branch = current_branch(path) or str(earlier["branch"] or "")
        return {
            "repo": ws.repo_id,
            "host_project": str(project),
            "base": branch,
            "base_commit": head_commit(path),
            "branch": branch,
            "takes_over": str(earlier["attempt"]),
        }
    return {
        "repo": ws.repo_id,
        "host_project": str(project),
        "base": host_base(ws),
        "remote": ws.remote,
        "branch": ws.branch,
    }


def _adopted_before(
    conn: sqlite3.Connection, task_id: str, attempt_id: str, repo: str
) -> dict[str, Any] | None:
    """The newest worktree a host made for an earlier, replaced or closed attempt of the task."""
    return row_dict(
        conn.execute(
            "SELECT w.* FROM adopted_worktrees w JOIN attempts a "
            "ON a.task_id = w.task_id AND a.attempt = w.attempt "
            "WHERE w.task_id = ? AND w.repo = ? AND w.attempt != ? "
            "AND a.phase IN ('replaced', 'closed') ORDER BY w.adopted_seq DESC LIMIT 1",
            (task_id, repo, attempt_id),
        ).fetchone()
    )


def _adopted_receipt(
    ctx: CommitContext,
    env: ToolEnv,
    row: Mapping[str, Any],
    found: Mapping[str, Any],
    worktree: Any,
) -> list[EventDraft]:
    """The ``attempt.worktree_adopted`` a receipt's ``worktree`` asks for (DN049 §3.2 item 3),
    or nothing when the adapter makes no worktrees and the receipt names none."""
    caps = SESSIONS.get(str(found["adapter"] or ""))
    host_made = caps is not None and caps.host_worktree
    if not host_made:
        if worktree is None:
            return []
        adapter = registry.adapter(str(found["adapter"] or ""))
        problems = adapter.check_worktree(worktree) if adapter is not None else []
        raise rejected(
            "这个会话适配器不登记宿主建的 worktree："
            + "；".join(problems or ["回执不应带 worktree"]),
            reason="worktree_unexpected",
        )
    task_id, attempt_id = str(row["task_id"]), str(found["attempt"])
    workdir = str(found["workdir"] or f"work/{task_id}/{attempt_id}")
    ws = _plan(ctx, env.config, row, attempt_id, workdir)
    if ws is None or ws.worktree is None:
        if worktree is not None:
            raise rejected(
                "这个任务没有仓库 worktree，回执不应带 worktree", reason="worktree_unexpected"
            )
        return []
    if worktree is None:
        raise rejected(
            "宿主建的 worktree 要在回执中交回（worktree: {path, branch}）",
            reason="worktree_missing",
        )
    adapter = registry.adapter(str(found["adapter"] or ""))
    told = adapter.check_worktree(worktree) if adapter is not None else []
    if told:
        # The host's own reading of its receipt (its fields, its paths) comes first.
        raise rejected(
            "回执的 worktree 不符合宿主的约定：" + "；".join(told),
            reason="worktree_rejected",
            problems=told,
        )
    taken = [
        Path(str(r["path"]))
        for r in ctx.conn.execute(
            "SELECT w.path FROM adopted_worktrees w JOIN attempts a "
            "ON a.task_id = w.task_id AND a.attempt = w.attempt "
            "WHERE NOT (w.task_id = ? AND w.attempt = ?) "
            "AND a.phase NOT IN ('replaced', 'closed')",
            (task_id, attempt_id),
        )
    ]
    others = [
        workdir_path(ctx.home, str(r["workdir"] or f"work/{r['task_id']}/{r['attempt']}"))
        for r in ctx.conn.execute(
            "SELECT task_id, attempt, workdir FROM attempts "
            "WHERE NOT (task_id = ? AND attempt = ?)",
            (task_id, attempt_id),
        )
    ]
    adopted = adopt(ctx.home, ws, worktree, taken=taken, others=others)
    return [
        EventDraft(
            type="attempt.worktree_adopted",
            task_id=task_id,
            revision=int(row["revision"]),
            attempt=attempt_id,
            data={"attempt": attempt_id, **adopted},
        )
    ]


def _delivery(
    config: EffectiveConfig, adapter: str | None, inp: Mapping[str, Any], kind: str, key: str
) -> dict[str, Any]:
    """``delivery`` for an event that sends the session something, when its host may lose an
    accepted message (DN049 §3.9): kept until the worker's next tsw call confirms it."""
    caps = SESSIONS.get(str(adapter or config.get("roles.worker.session")))
    if caps is None or caps.durable_delivery:
        return {}
    operation = opt_text(inp, "command_id") or key
    return {"delivery": {"operation_id": operation, "kind": kind}}


def _host_slots(config: EffectiveConfig) -> Mapping[str, str] | None:
    """The data directory's host's slot texts: what the worker instructions' copy is compared
    with (DN049 §3.5)."""
    return registry.configured_host(config).text_slots()


@tool(
    "attempt_start",
    "orchestrator",
    description=(
        "请求创建会话（attempt.start_requested，含预启动）；返回 {w:start_session} 用的 cwd 与 "
        "prompt（worker 说明加短指令或待命说明），原样传入"
    ),
)
def attempt_start(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    purpose = text(inp, "purpose")
    user_turn = flag(inp, "user_turn")
    given_workdir = workdir_input(inp)  # where the session is created
    given_title = opt_text(inp, "session_title")  # the main session's short title (DN037)
    spare = opt_text(inp, "spare")  # claim this spare session instead of creating one (DN038)
    if purpose not in ("dispatch", "prestart"):
        raise rejected(
            "purpose 必须是 dispatch 或 prestart", reason="invalid_input", field="purpose"
        )

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        if spare:
            return _claim_spare(ctx, env, row, spare, user_turn, given_title, output)
        guards.g_window(env.config, user_turn)
        current = current_attempt(ctx.conn, task_id)
        if purpose == "dispatch":
            require_status(row, "dispatching")
            if current is None or current["phase"] != "planned":
                raise rejected("派发中的 attempt 必须处于 planned", reason="invalid_attempt")
            attempt_id = str(current["attempt"])
            if (
                given_workdir
                and current["workdir"]
                and not same_dir(ctx.home, given_workdir, str(current["workdir"]))
            ):
                raise rejected(
                    "会话目录必须是派发时记录的执行目录",
                    reason="workdir_mismatch",
                    workdir=current["workdir"],
                )
        else:
            require_status(row, "ready", "waiting_dependency")
            if not env.config.get("scheduling.prestart.enabled"):
                raise rejected("配置关闭了预启动", reason="prestart_disabled")
            standby = ctx.conn.execute(
                "SELECT COUNT(*) AS n FROM attempts WHERE phase = 'standby' "
                "OR (phase = 'starting' AND purpose = 'prestart')"
            ).fetchone()["n"]
            limit = int(env.config.get("scheduling.prestart.max_standby"))
            if int(standby) >= limit:
                raise rejected("待命会话已达上限", reason="max_standby", limit=limit)
            if current is None or current["phase"] in ("replaced", "closed"):
                attempt_id = f"a{int(row['attempt_count']) + 1}"
            elif current["phase"] == "planned":
                attempt_id = str(current["attempt"])
            else:
                raise rejected(
                    "已有待命或可续用的会话", reason="g_one_attempt", phase=current["phase"]
                )
        guards.g_one_attempt(ctx.conn, task_id, allowed=None)
        # The session is created with the worker instructions at the top of its prompt
        # (DN012 §2): refuse before the directory and the worktree are made when the data
        # directory's copy is missing or not the current one.
        instructions, digest = worker_instructions(ctx.home.root, _host_slots(env.config))
        previous = attempt(ctx.conn, task_id, attempt_id)
        # Every prestart generation records its directory, the default included, so a retry
        # never inherits the directory of a generation that was not created. A new attempt
        # takes over the replaced or closed one's directory by default (DN002 §5.4).
        inherited = (
            _inherited_workdir(ctx.conn, task_id, attempt_id) if purpose == "prestart" else None
        )
        workdir = given_workdir or inherited or f"work/{task_id}/{attempt_id}"
        # The host creates the session in this directory and fails when it does not exist.
        recorded = current["workdir"] if purpose == "dispatch" and current is not None else None
        _ensure_dir(ctx.home, str(recorded or workdir))
        # A repository task works in a worktree of the repository inside that directory: the
        # session is created there (CC006 §3). It is made before anything is recorded; a
        # failure refuses the start like a directory that cannot be created.
        ws = _plan(ctx, env.config, row, attempt_id, str(recorded or workdir))
        caps = _worker_caps(env.config)
        # A host that makes the session's worktree itself (DN049 §3.2): tsw plans it and the
        # main session hands the host's worktree back with the receipt.
        host_made = caps is not None and caps.host_worktree and not caps.open_existing_dir
        create: dict[str, Any] | None = None
        if host_made and ws is not None and ws.worktree is not None:
            create = _host_create(ctx, env.config, row, ws, attempt_id)
            made = None
        else:
            made = ensure(ws) if ws is not None and ws.worktree is not None else None
        # The task's extra repositories get worktrees beside it (DN039 §1, T381).
        extra_made = _ensure_extras(ctx, env.config, row, attempt_id, str(recorded or workdir))
        chosen_worker = guidance.resolve_worker(env.config, row)
        frozen_attempt = {
            **(current or {}),
            "worker_model": chosen_worker["model"],
            "worker_effort": chosen_worker["effort"],
        }
        if purpose == "dispatch" and current is not None:
            _sync_dispatched_brief(ctx, env.config, row, current, attempt_row=frozen_attempt)
        generation = (int(previous["generation"]) if previous else 0) + 1
        # The title the session is created with, and the base the later titles are made of
        # (DN037): tsw renames a session only while it still has the title tsw gave it.
        base = _titles.base_title(task_id, str(row["title"]), given_title)
        session_title = _titles.creation_title(base, purpose, env.config)
        # A host that may start the session before the main session registers it gets a
        # one-time mark in the prompt, which the session names first (DN049 §3.3).
        binding = (
            _binding(task_id, attempt_id, generation, ctx.now)
            if caps is not None and not caps.open_existing_dir
            else None
        )
        data: dict[str, Any] = {
            "attempt": attempt_id,
            "generation": generation,
            "session_name": _session_name(env, task_id, attempt_id, generation),
            "purpose": purpose,
            "controller": env.caller.session_id,
            "adapter": str(env.config.get("roles.worker.session")),
            "worker": chosen_worker,
            "worker_model": chosen_worker["model"],
            "worker_effort": chosen_worker["effort"],
            **({"worktree": made} if made is not None else {}),
            **({"extra_worktrees": extra_made} if extra_made else {}),
            "worker_instructions_sha256": digest,
            "title_base": base,
            "session_title": session_title,
            **({"binding": binding} if binding else {}),
            **({"create": create} if create is not None else {}),
        }
        if caps is not None and caps.launch_options is not None:
            data["launch_options"] = caps.launch_options(
                chosen_worker["model"], chosen_worker["effort"]
            )
        # What the main session passes to start_session unchanged, and which version of the
        # instructions this session gets (the worker's hooks tell it of a newer one).
        output["prompt"] = worker_prompt(instructions, task_id, attempt_id, purpose, binding)
        output["session_title"] = session_title
        output["worker"] = chosen_worker
        if create is not None:
            output["create"] = create
        record_given(ctx.home.root, str(data["session_name"]), digest)
        if purpose == "prestart":
            # The brief is written now, at the current revision, so what was decided for the
            # task is on disk before the context that decided it is gone; dispatch and every
            # requirement change rewrite it (DN035).
            read_set = _read_set(ctx.conn, task_id)
            brief_path = _brief_path(task_id, attempt_id)
            ctx.storage.put_artifact(
                brief_path,
                _brief(
                    ctx,
                    row,
                    attempt_id,
                    workdir,
                    read_set,
                    env.config,
                    attempt_row=frozen_attempt,
                ).encode("utf-8"),
            )
            data |= {
                "workdir": workdir,
                "brief_path": brief_path,
                "brief_revision": int(row["revision"]),
                "read_set": read_set,
            }
        return [
            EventDraft(
                type="attempt.start_requested",
                task_id=task_id,
                revision=int(row["revision"]),
                attempt=attempt_id,
                data=data,
            )
        ]

    output: dict[str, Any] = {}
    command = _cmd(env, "attempt_start", inp, build)
    command.output = output
    return command


# Why a claim cannot go ahead once the task is dispatching: the dispatch is abandoned (T09) so
# the task is ready again, its slot and resources free, and listed to start (DN038).
SPARE_ABANDON = frozenset(
    {
        "no_spare",
        "spare_unavailable",
        "spare_expired",
        "spare_dir_exists",
        "spare_dir_mismatch",
        "spare_model_mismatch",
    }
)


def _claim_spare(  # noqa: PLR0917 - a claim is made of exactly these
    ctx: CommitContext,
    env: ToolEnv,
    row: dict[str, Any],
    spare: str,
    user_turn: bool,
    given_title: str | None,
    output: dict[str, Any],
) -> list[EventDraft]:
    """``attempt_start`` with ``spare``: a dispatch that claims a spare session (DN038).

    No session is created, so the turn need not be the user's (G-WINDOW does not apply); in the
    user's own turn the orchestrator creates the session instead and a spare is refused. The
    worktree (or the session's folder) is planned but not made: the session makes it and moves
    there, the only move the host allows outside the user's turn (T363 probes). When no spare
    can take the task after all (taken meanwhile, gone, too old, a folder it could not make), the
    dispatch is abandoned instead of left hanging.
    """
    task_id = str(row["task_id"])
    if user_turn:
        raise rejected("用户本人的 turn 中直接新建会话，不用备用会话", reason="spare_in_user_turn")
    require_status(row, "dispatching")
    current = current_attempt(ctx.conn, task_id)
    if current is None or current["phase"] != "planned":
        raise rejected("派发中的 attempt 必须处于 planned", reason="invalid_attempt")
    try:
        return _claim(ctx, env, row, current, spare, given_title, output)
    except TswError as exc:
        reason = str(exc.details.get("reason") or "")
        if reason not in SPARE_ABANDON:
            raise
        output.clear()
        output.update({"abandoned": True, "reason": reason, "message": exc.message, **exc.details})
        return [
            EventDraft(
                type="attempt.dispatch_abandoned",
                task_id=task_id,
                revision=int(row["revision"]),
                attempt=str(current["attempt"]),
                data={
                    "transition": "T09",
                    "attempt": current["attempt"],
                    "generation": int(current["generation"] or 0),
                    "reason": reason,
                    # Kept so a retry tells "check these first" from "none" (PR #110 review).
                    **(
                        {"unverified": exc.details["unverified"]}
                        if "unverified" in exc.details
                        else {}
                    ),
                },
            )
        ]


def _claim(  # noqa: PLR0917 - a claim is made of exactly these
    ctx: CommitContext,
    env: ToolEnv,
    row: dict[str, Any],
    current: Mapping[str, Any],
    spare: str,
    given_title: str | None,
    output: dict[str, Any],
) -> list[EventDraft]:
    task_id = str(row["task_id"])
    if not env.config.get("scheduling.spare.enabled"):
        raise rejected("配置关闭了备用会话池（scheduling.spare.enabled）", reason="no_spare")
    attempt_id = str(current["attempt"])
    guards.g_one_attempt(ctx.conn, task_id, allowed=None)
    # The claimed session gets the worker instructions from the copy (its prompt has none): the
    # copy must be there and current, as for a created session (DN012 §2).
    _, digest = worker_instructions(ctx.home.root, _host_slots(env.config))
    sid = spare
    host = _spares.HOST_POOL.get()
    wanted_model = guidance.worker_overrides(row).get("model")
    if sid == "auto":
        free = [
            r
            for r in _spares.usable(ctx.conn, env.config, ctx.now)
            if _spare_matches_worker(r, row)
        ]
        if not free:
            raise _no_spare(**({"wanted_model": wanted_model} if wanted_model else {}))
        sid = str(free[0]["spare_id"])
    elif host is not None and host.get(sid) not in _spares.CLAIMABLE:
        if host.get(sid) == _spares.UNVERIFIED:
            raise _no_spare(spare_id=sid)
        raise rejected("这个备用会话已不在池中", reason="no_spare", spare_id=sid)
    else:
        candidate = _spares.get(ctx.conn, sid)
        if not _spare_matches_worker(candidate, row):
            raise rejected(
                "备用会话的启动模型与任务指定的 worker.model 不一致，不能认领",
                reason="spare_model_mismatch",
                spare_id=sid,
                wanted_model=wanted_model,
                spare_model=candidate.get("model"),
            )
    # Not running: the claim message wakes it; the main session checks it is still there first.
    running = None if host is None else host.get(sid) == _spares.RUNNING
    workdir = str(current["workdir"] or f"work/{task_id}/{attempt_id}")
    base_dir = workdir_path(ctx.home, workdir)
    if not _within_work(ctx.home, base_dir):
        raise rejected(
            "执行目录不在数据目录的 work/ 之下，不能用备用会话",
            reason="spare_dir_mismatch",
            workdir=workdir,
        )
    ws = _plan(ctx, env.config, row, attempt_id, workdir)
    if ws is not None and ws.taken_over:
        raise rejected(
            "接手原执行目录的 worktree 不能用备用会话（会话只能移到自己建的目录）",
            reason="spare_dir_exists",
            taken_over=ws.taken_over,
        )
    branch: str | None = None
    worktree: dict[str, Any] | None = None
    if ws is not None and ws.worktree is not None:
        command, worktree = spare_command(ws)
        target = ws.worktree
        branch = ws.branch
    else:
        target = base_dir / sid
        if target.exists():
            raise rejected(
                "会话目录已存在：备用会话只能移到自己建的目录",
                reason="spare_dir_exists",
                path=str(target),
            )
        command = "mkdir -p " + shlex.quote(str(target).replace("\\", "/"))
    # The extra repositories' worktrees are no folder the session moves into: tsw makes them
    # (DN039 §1).
    extra_made = _ensure_extras(ctx, env.config, row, attempt_id, workdir)
    spare_row, claim = _spares.task_claim(
        ctx.conn, sid, task_id, attempt_id, target, branch, env.config, ctx.now
    )
    spare_model = str(spare_row.get("model") or env.config.get("roles.worker.model"))
    spare_effort = str(spare_row.get("effort") or env.config.get("roles.worker.effort"))
    spare_worker = {"model": spare_model, "effort": spare_effort}
    _sync_dispatched_brief(
        ctx,
        env.config,
        row,
        current,
        spare=(sid, str(target)),
        attempt_row={**current, "worker_model": spare_model, "worker_effort": spare_effort},
    )
    previous = attempt(ctx.conn, task_id, attempt_id)
    generation = (int(previous["generation"]) if previous else 0) + 1
    base = _titles.base_title(task_id, str(row["title"]), given_title)
    data: dict[str, Any] = {
        "attempt": attempt_id,
        "generation": generation,
        "session_name": spare_row["session_name"],
        "purpose": "dispatch",
        "controller": env.caller.session_id,
        "adapter": str(env.config.get("roles.worker.session")),
        "worker": spare_worker,
        "worker_model": spare_model,
        "worker_effort": spare_effort,
        "spare": sid,
        "spare_target": str(target),
        # What the orchestrator sends: kept with the event so a retried call gives it back.
        "spare_session": spare_row["session_ref"],
        **({"spare_running": running} if running is not None else {}),
        "claim_message": _spares.claim_message(task_id, attempt_id, sid, command, target),
        **({"worktree": worktree} if worktree is not None else {}),
        **({"extra_worktrees": extra_made} if extra_made else {}),
        "worker_instructions_sha256": digest,
        "title_base": base,
        # The session keeps the spare's title until the main session renames it (DN037).
        "session_title": spare_row["title"],
    }
    output.update(
        {
            "spare_id": sid,
            "session_id": spare_row["session_ref"],
            "generation": generation,
            "claim_message": data["claim_message"],
            "target": str(target),
            "title_base": base,
            "worker": spare_worker,
            **({"running": running} if running is not None else {}),
        }
    )
    return [
        EventDraft(
            type="attempt.start_requested",
            task_id=task_id,
            revision=int(row["revision"]),
            attempt=attempt_id,
            data=data,
        ),
        claim,
    ]


def _within_work(home: Home, path: Path) -> bool:
    root = os.path.normcase(os.path.realpath(home.root / "work"))
    here = os.path.normcase(os.path.realpath(path))
    return here == root or here.startswith(root.rstrip("\\/") + os.sep)


@tool("attempt_reconcile", "orchestrator", description="会话创建结果对账（T08 / T09 / 迟到会话）")
def attempt_reconcile(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    attempt_id = text(inp, "attempt")
    generation = integer(inp, "generation", minimum=1)
    outcome = text(inp, "outcome")
    session_ref = opt_text(inp, "session_ref")
    receipt = mapping(inp, "receipt", required=False)
    # The title the session was actually created with, when it is not the one attempt_start
    # returned (DN037).
    used_title = opt_text(inp, "session_title")
    titled = {"session_title": used_title} if used_title else {}
    # The worktree a host made for the session (DN049 §3.2): {path, branch}.
    worktree = inp.get("worktree")
    if outcome not in ("created", "not_created"):
        raise rejected(
            "outcome 必须是 created 或 not_created", reason="invalid_input", field="outcome"
        )

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        found = attempt(ctx.conn, task_id, attempt_id)
        if found is None:
            raise rejected("attempt 不存在", reason="invalid_attempt")
        revision = int(row["revision"])
        current_gen = int(found["generation"]) == generation and bool(found["generation_valid"])
        if outcome == "created" and not (current_gen and found["phase"] == "starting"):
            if not session_ref:
                raise rejected("迟到会话需要会话引用", reason="invalid_input", field="session_ref")
            return [
                EventDraft(
                    type="attempt.late_session",
                    task_id=task_id,
                    revision=revision,
                    attempt=attempt_id,
                    data={
                        "attempt": attempt_id,
                        "generation": generation,
                        "session_ref": session_ref,
                    },
                )
            ]
        if found["phase"] != "starting" or not current_gen:
            raise rejected("只能对当前有效代次的 starting 阶段对账", reason="invalid_attempt")
        # An attempt claiming a spare session binds that session and no other (DN038).
        claimed = _spares.claimed_for(ctx.conn, task_id, attempt_id)
        if claimed is not None and outcome == "created" and session_ref != claimed["session_ref"]:
            raise rejected(
                "认领的是备用会话：session_ref 必须是它的会话 ID",
                reason="spare_session_mismatch",
                session_ref=claimed["session_ref"],
            )
        if outcome == "not_created":
            drafts = []
            if claimed is not None and claimed["status"] == "claimed":
                # The spare session could not be reached: it leaves the pool (DN038 step 6).
                drafts.append(
                    EventDraft(
                        type="spare.lost",
                        data={"spare_id": claimed["spare_id"], "reason": "not_reached"},
                    )
                )
            drafts += [
                EventDraft(
                    type="attempt.not_created",
                    task_id=task_id,
                    revision=revision,
                    attempt=attempt_id,
                    data={"attempt": attempt_id, "generation": generation},
                )
            ]
            if found["purpose"] == "dispatch" and row["status"] == "dispatching":
                drafts.append(
                    EventDraft(
                        type="attempt.dispatch_abandoned",
                        task_id=task_id,
                        revision=revision,
                        attempt=attempt_id,
                        data={"transition": "T09", "attempt": attempt_id, "generation": generation},
                    )
                )
            return drafts
        if not session_ref:
            raise rejected("创建成功需要会话引用", reason="invalid_input", field="session_ref")
        if row["status"] in ("cancelled", "archived", "accepted", "done"):
            # The task no longer wants this session: record it so the caller stops it.
            return [
                EventDraft(
                    type="attempt.late_session",
                    task_id=task_id,
                    revision=revision,
                    attempt=attempt_id,
                    data={
                        "attempt": attempt_id,
                        "generation": generation,
                        "session_ref": session_ref,
                    },
                )
            ]
        adopted = _adopted_receipt(ctx, env, row, found, worktree)
        if found["purpose"] == "prestart":
            return [
                *adopted,
                EventDraft(
                    type="attempt.prestarted",
                    task_id=task_id,
                    revision=revision,
                    attempt=attempt_id,
                    data={
                        "attempt": attempt_id,
                        "session_ref": session_ref,
                        "generation": generation,
                        **titled,
                    },
                ),
            ]
        require_status(row, "dispatching")
        _require_current_brief(row, found)
        if not flag(inp, "brief_delivered"):
            raise rejected("新建会话须确认任务书已送达", reason="brief_not_delivered")
        guards.g_one_attempt(ctx.conn, task_id, allowed=attempt_id)
        sent = _delivery(
            env.config,
            found["adapter"],
            inp,
            "brief",
            f"{task_id}/{attempt_id}/g{generation}/brief",
        )
        return [
            *adopted,
            EventDraft(
                type="attempt.bound",
                task_id=task_id,
                revision=revision,
                attempt=attempt_id,
                data={
                    "transition": "T08",
                    "attempt": attempt_id,
                    "session_ref": session_ref,
                    "generation": generation,
                    "receipt": receipt or {},
                    **titled,
                    **sent,
                },
            ),
        ]

    return _cmd(env, "attempt_reconcile", inp, build)


@tool("attempt_deliver", "orchestrator", description="向待命会话投递任务书（T08）")
def attempt_deliver(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        require_status(row, "dispatching")
        current = current_attempt(ctx.conn, task_id)
        if (
            current is None
            or current["phase"] != "standby"
            or not guards.controllable(current, env.caller.session_id, ctx.conn)
        ):
            raise rejected("没有由当前主会话控制的待命会话", reason="attempt_uncontrollable")
        _require_current_brief(row, current)
        sent = _delivery(
            env.config,
            current["adapter"],
            inp,
            "brief",
            f"{task_id}/{current['attempt']}/r{row['revision']}/deliver",
        )
        return [
            EventDraft(
                type="attempt.brief_delivered",
                task_id=task_id,
                revision=int(row["revision"]),
                attempt=str(current["attempt"]),
                data={"transition": "T08", "attempt": current["attempt"], **sent},
            )
        ]

    return _cmd(env, "attempt_deliver", inp, build)


def _refresh_preferences(
    ctx: CommitContext,
    row: Mapping[str, Any],
    current: Mapping[str, Any],
    read_set: list[str],
    config: EffectiveConfig,
    *,
    added: Sequence[str],
) -> str | None:
    """On continuation, bring the session's brief up to the preferences' state now (DN044
    §1.1): preferences just added, or cited ones replaced or revoked since the brief was written
    (review r2 F3). The brief is rewritten at its own revision only when its preference lines
    change; returns its path then."""
    path = current["brief_path"]
    if not path or int(current["brief_revision"] or 0) != int(row["revision"]):
        return None
    attempt_id = str(current["attempt"])
    workdir = str(current["workdir"] or f"work/{row['task_id']}/{attempt_id}")
    brief = _brief(ctx, row, attempt_id, workdir, read_set, config, attempt_row=current)
    try:
        old = ctx.storage.read_artifact(str(path)).decode("utf-8")
    except OSError:
        old = ""

    # Preferences just added always rewrite and signal: a retry after a failed append finds the
    # brief already written but the read set not yet recorded (PR #52 review).
    if not added and preference_block(brief) == preference_block(old):
        return None
    ctx.storage.put_artifact(str(path), brief.encode("utf-8"))
    return str(path)


@tool("attempt_continue", "orchestrator", description="续用原会话（T08）或扩大授权读取集合")
def attempt_continue(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    extra_reads = strings(items(inp, "read_set", required=False), "read_set")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        current = current_attempt(ctx.conn, task_id)
        if (
            current is None
            or current["phase"] not in ("live", "stopped")
            or not guards.controllable(current, env.caller.session_id, ctx.conn)
        ):
            raise rejected("没有由当前主会话控制的原会话", reason="attempt_uncontrollable")
        before = loads(current["read_set"], [])
        added = [n for n in dict.fromkeys(extra_reads) if is_ref(n) and n not in before]
        _check_preference_reads(ctx.conn, row, added)
        read_set = sorted({*before, *extra_reads})
        data: dict[str, Any] = {"attempt": current["attempt"], "read_set": read_set}
        # Every check that can refuse comes before the brief is touched (review r2 F4).
        if row["status"] == "dispatching":
            _require_current_brief(row, current)
            data["transition"] = "T08"
        else:
            require_status(row, "in_progress", "waiting_user", "verifying")
        rewritten = _refresh_preferences(ctx, row, current, read_set, env.config, added=added)
        if rewritten:
            data["brief_rewritten"] = {"path": rewritten, "preferences": added}
        return [
            EventDraft(
                type="attempt.continued",
                task_id=task_id,
                revision=int(row["revision"]),
                attempt=str(current["attempt"]),
                data=data,
            )
        ]

    return _cmd(env, "attempt_continue", inp, build)


@tool(
    "attempt_update",
    "orchestrator",
    description="记录 attempt 的平台事实（stopped / replaced / closed / lost）",
)
def attempt_update(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    attempt_id = text(inp, "attempt")
    event = text(inp, "event")
    evidence = text(inp, "evidence")
    if event not in ("stopped", "replaced", "closed", "lost"):
        raise rejected(
            "event 必须是 stopped、replaced、closed 或 lost", reason="invalid_input", field="event"
        )

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        found = attempt(ctx.conn, task_id, attempt_id)
        if found is None:
            raise rejected("attempt 不存在", reason="invalid_attempt")
        data: dict[str, Any] = {"attempt": attempt_id, "evidence": evidence}
        if event == "lost":
            if row["status"] == "in_progress" and row["current_attempt"] == attempt_id:
                data["transition"] = "T15"
                return [
                    EventDraft(
                        type="attempt.lost",
                        task_id=task_id,
                        revision=int(row["revision"]),
                        attempt=attempt_id,
                        data=data,
                    )
                ]
            event_type = "attempt.replaced"  # a lost standby or stopped session
        elif event == "replaced":
            if (
                row["status"] in ("dispatching", "in_progress", "waiting_user")
                and row["current_attempt"] == attempt_id
            ):
                raise rejected(
                    "占用名额的 attempt 不能直接替换，先暂停或经 T15", reason="invalid_state"
                )
            if found["phase"] == "starting":
                raise rejected("starting 阶段须先对账", reason="reconcile_first")
            event_type = "attempt.replaced"
        else:
            event_type = f"attempt.{event}"
        return [
            EventDraft(
                type=event_type,
                task_id=task_id,
                revision=int(row["revision"]),
                attempt=attempt_id,
                data=data,
            )
        ]

    return _cmd(env, "attempt_update", inp, build)


# ---------------------------------------------------------------------- pause and resume


@tool("task_pause", "orchestrator", "worker", description="暂停（T10 / T14 / T19）")
def task_pause(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    pause = {
        "category": text(inp, "category"),
        "owner": text(inp, "owner"),
        "next_action": text(inp, "next_action"),
        "resume_condition": text(inp, "resume_condition"),
    }
    worker_stopped = flag(inp, "worker_stopped")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        guards.g_pause(pause)
        current = current_attempt(ctx.conn, task_id)
        data: dict[str, Any] = {"pause": dict(pause)}
        if env.caller.role == "worker":
            worker_attempt(ctx.conn, env, task_id)
            if row["status"] != "in_progress":
                raise rejected("worker 只能暂停自己执行中的任务（T14）", reason="role_denied")
        status = row["status"]
        if status == "dispatching":
            if pause["category"] != "workdir_conflict":
                raise rejected("派发中只能因执行目录冲突暂停", reason="invalid_state")
            data["transition"] = "T10"
        elif status == "in_progress":
            if not worker_stopped:
                raise rejected("暂停前 worker 必须已停止", reason="worker_not_stopped")
            data["transition"] = "T14"
            if current is not None:
                data["attempt_stopped"] = current["attempt"]
        elif status == "verifying":
            if pause["category"] not in ("integration_blocked", "failure"):
                raise rejected("核验中只能因集成受阻或失败暂停", reason="invalid_state")
            data["transition"] = "T19"
            data["pause"]["resume_target"] = "verifying"
        else:
            raise rejected("当前状态不能暂停", reason="invalid_state", status=status)
        return [
            EventDraft(
                type="task.paused", task_id=task_id, revision=int(row["revision"]), data=data
            )
        ]

    return _cmd(env, "task_pause", inp, build)


def _submission_valid(conn: sqlite3.Connection, row: Mapping[str, Any]) -> bool:
    submission = loads(row["submission"], None)
    if not submission or int(submission.get("revision", -1)) != int(row["revision"]):
        return False
    bindings = {
        str(r["dep_id"]): int(r["bound_revision"])
        for r in conn.execute(
            "SELECT dep_id, bound_revision FROM dependencies WHERE task_id = ?", (row["task_id"],)
        )
    }
    return bindings == submission.get("dependencies", {})


@tool("task_resume", "orchestrator", description="恢复（T20 / T21 / T27，按 DN002 §5.2 选择）")
def task_resume(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    if not flag(inp, "condition_met"):
        raise rejected("恢复条件尚未满足", reason="resume_condition")
    note = text(inp, "note")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        require_status(row, "paused")
        pause = loads(row["pause"], {})
        resources = loads(row["resources"], [])
        current = current_attempt(ctx.conn, task_id)

        def admissible() -> bool:
            try:
                guards.g_slot(ctx.conn, env.config)
                guards.g_cap(ctx.conn, env.config, row)
                guards.g_res(ctx.conn, task_id, resources)
                guards.g_dep(ctx.conn, task_id)
            except Exception:
                return False
            return True

        data: dict[str, Any] = {"note": note, "resources": resources}
        if pause.get("resume_target") == "verifying" and _submission_valid(ctx.conn, row):
            # T27 only; when it cannot be admitted now the task stays paused with its evidence.
            guards.g_slot(ctx.conn, env.config)
            guards.g_res(ctx.conn, task_id, resources)
            guards.g_dep(ctx.conn, task_id)
            data["transition"] = "T27"
        elif (
            current is not None
            and current["phase"] in ("live", "stopped")
            and guards.controllable(current, env.caller.session_id, ctx.conn)
            and admissible()
        ):
            data.update(transition="T20", attempt=current["attempt"])
        else:
            data["transition"] = "T21"
        return [
            EventDraft(
                type="task.resumed", task_id=task_id, revision=int(row["revision"]), data=data
            )
        ]

    return _cmd(env, "task_resume", inp, build)


# ---------------------------------------------------------------------- judgment (DN016 §6)


@tool(
    "judge",
    "orchestrator",
    description="主会话判断：回答、追加轮次、认定不成立、批准延后、调整方向或交给人类",
)
def judge(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    decision = text(inp, "decision")
    rationale = text(inp, "rationale")
    basis = strings(items(inp, "basis"), "basis")
    confidence = text(inp, "confidence")
    item_ids = strings(items(inp, "items"), "items")
    if decision not in ("answer", "extend", "overrule", "defer", "feedback", "escalate"):
        raise rejected("未知的决定", reason="invalid_input", field="decision")
    if confidence not in ("high", "medium", "low"):
        raise rejected(
            "confidence 必须是 high、medium 或 low", reason="invalid_input", field="confidence"
        )

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        reask = row["status"] == "waiting_user"
        if reask:
            # DN034 §1: requests superseded by a requirement change are asked again for the
            # new revision; the task stays waiting for the user.
            pending = ctx.conn.execute(
                "SELECT 1 FROM input_requests WHERE task_id = ? AND status = 'pending'", (task_id,)
            ).fetchone()
            if pending is not None or decision != "escalate":
                raise rejected(
                    "等待用户时只能在原请求作废后按新 revision 重新提问",
                    reason="invalid_state",
                )
        else:
            require_status(row, "in_progress")
        revision, cycle = int(row["revision"]), int(row["cycle"])
        current = current_attempt(ctx.conn, task_id)
        assert current is not None
        triggers = []
        for item_id in item_ids:
            found = row_dict(
                ctx.conn.execute(
                    "SELECT * FROM judgments WHERE item_id = ? AND task_id = ?", (item_id, task_id)
                ).fetchone()
            )
            if found is None or found["status"] != "open":
                raise rejected("没有待判断的事项", reason="judgment_not_open", item=item_id)
            triggers.append(str(found["trigger"]))
        decision_id = _decision_id(ctx.conn, task_id)
        record = EventDraft(
            type="orchestrator.decision",
            task_id=task_id,
            revision=revision,
            data={
                "decision_id": decision_id,
                "trigger": ",".join(triggers),
                "decision": decision,
                "rationale": rationale,
                "basis": basis,
                "confidence": confidence,
                "answer": inp.get("answer"),
                "resolves": item_ids if decision in ("answer",) else [],
            },
        )
        base = {
            "attempt": current["attempt"],
            "cycle": cycle,
            "decision_id": decision_id,
            "resolves": item_ids,
        }
        if decision == "answer":
            text(inp, "answer")
            return [record]
        if decision == "extend":
            rounds = integer(inp, "rounds", minimum=1)
            if "review.budget_exhausted" not in triggers:
                raise rejected("只有评审预算用完时才能追加轮次", reason="invalid_trigger")
            cyc = review_cycle(ctx.conn, task_id, str(current["attempt"]), cycle)
            limit = int(env.config.get("review.orchestrator_extension_limit"))
            if int(cyc["orchestrator_extension"]) + rounds > limit:
                raise rejected(
                    "主会话累计追加超过上限，只能交给人类", reason="extension_limit", limit=limit
                )
            return [
                record,
                EventDraft(
                    type="review.budget_extended",
                    task_id=task_id,
                    revision=revision,
                    data={**base, "rounds": rounds, "source_kind": "orchestrator"},
                ),
            ]
        if decision in ("overrule", "defer"):
            refs = items(inp, "findings")
            checked = []
            for ref in refs:
                if not isinstance(ref, dict):
                    raise rejected("findings 元素应为 {round, finding}", reason="invalid_input")
                found = ctx.conn.execute(
                    "SELECT 1 FROM findings WHERE task_id = ? AND attempt = ? AND cycle = ? AND "
                    "round = ? AND finding_id = ? AND blocking = 1",
                    (task_id, current["attempt"], cycle, ref.get("round"), ref.get("finding")),
                ).fetchone()
                if found is None:
                    raise rejected("本周期没有这个阻断项", reason="finding_not_found", ref=ref)
                checked.append({"round": ref["round"], "finding": ref["finding"]})
            event = (
                "review.finding_overruled" if decision == "overrule" else "review.defer_approved"
            )
            return [
                record,
                EventDraft(
                    type=event,
                    task_id=task_id,
                    revision=revision,
                    data={**base, "findings": checked},
                ),
            ]
        if decision == "feedback":
            return [
                record,
                EventDraft(
                    type="orchestrator.feedback",
                    task_id=task_id,
                    revision=revision,
                    data={**base, "feedback": text(inp, "feedback")},
                ),
            ]
        # escalate: T11
        request_id = _next_request_id(ctx.conn, task_id)
        return [
            record,
            EventDraft(
                type="input.escalated",
                task_id=task_id,
                revision=revision,
                data={
                    **({} if reask else {"transition": "T11"}),
                    "request_id": request_id,
                    "kind": "escalation",
                    "question": text(inp, "question"),
                    "binding": {
                        "revision": revision,
                        "attempt": current["attempt"],
                        "generation": int(current["generation"]),
                        "cycle": cycle,
                        "substate": row["substate"] if not reask else "executing",
                        "judgments": item_ids,
                        "decision_id": decision_id,
                    },
                    "resolves": item_ids,
                },
            ),
        ]

    return _cmd(env, "judge", inp, build)


# ---------------------------------------------------------------------- verification and acceptance


@tool("feedback", "orchestrator", description="核验后给出剩余工作（T17）")
def feedback(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    work = strings(items(inp, "items"), "items")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        require_status(row, "verifying")
        if not work:
            raise rejected("反馈必须列出具体剩余工作", reason="invalid_input", field="items")
        return [
            EventDraft(
                type="orchestrator.feedback",
                task_id=task_id,
                revision=int(row["revision"]),
                data={"transition": "T17", "items": work},
            )
        ]

    return _cmd(env, "feedback", inp, build)


@tool("integrate", "orchestrator", description="集成进展（verifying 内部）")
def integrate(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    repo = text(inp, "repo")
    status = text(inp, "status")
    if status not in ("started", "conflict", "completed", "withdrawn"):
        raise rejected(
            "status 必须是 started、conflict、completed 或 withdrawn", reason="invalid_input"
        )

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        if status != "withdrawn":
            require_status(row, "verifying")
        return [
            EventDraft(
                type=f"integration.{status}",
                task_id=task_id,
                revision=int(row["revision"]),
                data={"repo": repo, "detail": inp.get("detail")},
            )
        ]

    return _cmd(env, "integrate", inp, build)


@tool(
    "output_link",
    "orchestrator",
    "worker",
    description="登记 PR 或产出（worker 登记草稿，主会话核验）",
)
def output_link(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    kind = text(inp, "type")
    data = {
        "output_id": text(inp, "output_id"),
        "type": kind,
        "ref": text(inp, "ref"),
        "role": opt_text(inp, "role"),
        "delivery": opt_text(inp, "delivery"),
        "evidence": strings(items(inp, "evidence"), "evidence"),
        "verified_at": None,
    }

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        if env.caller.role == "worker":
            worker_attempt(ctx.conn, env, task_id)
        else:
            data["verified_at"] = text(inp, "verified_at")
        event = "pr.registered" if kind == "pr" else "output.registered"
        return [
            EventDraft(type=event, task_id=task_id, revision=int(row["revision"]), data=dict(data))
        ]

    return _cmd(env, "output_link", inp, build)


@tool("task_accept", "orchestrator", sync_after=True, description="主会话技术验收（T18，G-ACCEPT）")
def task_accept(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    verified_head = text(inp, "verified_head")
    results = items(inp, "acceptance")
    summary = text(inp, "summary")
    post_merge = opt_text(inp, "post_merge")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        require_status(row, "verifying")
        revision = int(row["revision"])
        submission = loads(row["submission"], None)
        if (
            not submission
            or int(submission["revision"]) != revision
            or not _submission_valid(ctx.conn, row)
        ):
            raise rejected(
                "提交证据不属于当前 revision 或依赖绑定已变", reason="g_accept", check="revision"
            )
        if verified_head != submission["head"]:
            raise rejected("核对的 HEAD 与提交 HEAD 不一致", reason="g_accept", check="head")
        checked = guards.g_accept_items(
            loads(row["acceptance"], []), results, task_id=task_id, revision=revision
        )
        current = current_attempt(ctx.conn, task_id)
        assert current is not None
        review = guards.submitted_review(row, submission)
        review_mode = review["mode"]
        if review_mode == "off":
            # Submitted with self-review turned off by the user (DN004 §9): the recorded mode
            # and its source are the evidence; there is no review to recheck.
            recheck = {"rounds": list(submission.get("rounds") or [])}
        else:
            recheck = guards.g_submit(
                ctx.conn,
                env.config,
                {**row, "cycle": submission["cycle"]},
                str(current["attempt"]),
                str(submission["head"]),
            )
        guards.g_dep(ctx.conn, task_id)
        verified = ctx.conn.execute(
            "SELECT output_id FROM outputs WHERE task_id = ? AND verified_at IS NOT NULL",
            (task_id,),
        ).fetchall()
        if not verified:
            raise rejected("没有已核验登记的 PR 或产出", reason="g_accept", check="outputs")
        merge = submission.get("merge")
        # The merges in the task's extra repositories are checked the same way (DN039 §1).
        extra_merges: list[dict[str, Any]] = list(submission.get("extra_merges") or [])
        merges = ([merge] if merge else []) + extra_merges
        if merges:
            # The worker merged and waited for the merge commit's CI before submitting: the
            # orchestrator checks the evidence it attached (DN002 G-ACCEPT, decision 0003).
            for each in merges:
                if not ctx.conn.execute(
                    "SELECT 1 FROM outputs WHERE task_id = ? AND type = 'pr' AND ref = ? "
                    "AND verified_at IS NOT NULL",
                    (task_id, each["pr"]),
                ).fetchone():
                    raise rejected(
                        "worker 合并的 PR 尚未核验登记",
                        reason="g_accept",
                        check="merged_pr",
                        pr=each["pr"],
                    )
            if not (post_merge and post_merge.strip()):
                raise rejected(
                    "worker 已合并：须写明对 worker 所附合并证据（合并提交、CI 链接、live）的核对",
                    reason="g_accept",
                    check="post_merge",
                )
        open_integrations = ctx.conn.execute(
            "SELECT repo FROM integrations WHERE task_id = ? AND status IN ('started', 'conflict')",
            (task_id,),
        ).fetchall()
        if open_integrations:
            raise rejected(
                "集成尚未完成",
                reason="g_accept",
                check="integration",
                repos=[r[0] for r in open_integrations],
            )
        if ctx.conn.execute(
            "SELECT 1 FROM input_requests WHERE task_id = ? AND status = 'pending'", (task_id,)
        ).fetchone():
            raise rejected("仍有待答输入请求", reason="g_accept", check="pending_input")
        review_path = f"runs/{task_id}/{current['attempt']}/review.md"
        lines = [f"# 主控验收 {task_id} revision {revision}", "", summary, "", "## 验收逐项", ""]
        lines += [
            f"- {c['item']}：{'已完成' if c['status'] == 'done' else '用户明确替代'}"
            for c in checked
        ]
        if merges:
            lines += ["", "## 合并后核对", ""]
            for each in merges:
                where = f"（附加仓库 {each['repo']}）" if each.get("repo") else ""
                lines += [
                    f"- worker 合并{where}：{each['pr']}（合并提交 {each['merge_commit']}）",
                    *(
                        [f"- 合并提交的 CI：{each['ci']['conclusion']}（{each['ci']['url']}）"]
                        if each.get("ci")
                        else []
                    ),
                    *([f"- live：{each['live']}"] if each.get("live") else []),
                ]
            lines.append(f"- 主会话核对：{post_merge}")
        decisions = ctx.conn.execute(
            "SELECT decision_id, decision, rationale FROM decisions WHERE task_id = ? ORDER BY "
            "sequence",
            (task_id,),
        ).fetchall()
        if decisions:
            lines += ["", "## 主会话决定", ""] + [
                f"- {d['decision_id']} {d['decision']}：{d['rationale']}" for d in decisions
            ]
        ctx.storage.put_artifact(review_path, ("\n".join(lines) + "\n").encode("utf-8"))
        return [
            EventDraft(
                type="task.accepted",
                task_id=task_id,
                revision=revision,
                data={
                    "transition": "T18",
                    "acceptance": checked,
                    "head": verified_head,
                    "review_path": review_path,
                    "reviews": recheck["rounds"],
                    "review": review,
                    **({"review_mode": "off"} if review_mode == "off" else {}),
                    **({"post_merge": post_merge} if merges else {}),
                },
            )
        ]

    return _cmd(env, "task_accept", inp, build)


@tool("user_accept", "orchestrator", "user", sync_after=True, description="用户验收（T22，G-USER）")
def user_accept(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    source_in = mapping(inp, "user_source")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        require_status(row, "done")
        source = guards.g_user(
            source_in,
            task_id=task_id,
            revision=int(row["revision"]),
            kind="accept",
            role=env.caller.role,
        )
        if int(row["stale"]):
            raise rejected("任务有未解决的 stale 标记", reason="stale")
        if task_id in guards.invalidated(ctx.conn):
            # An upstream change anywhere in the chain, even before sync records it, blocks it.
            raise rejected(
                "上游依赖已变化，先运行 sync",
                reason="stale",
                dependencies=guards.dependency_problems(
                    ctx.conn, task_id, guards.invalidated(ctx.conn)
                ),
            )
        if ctx.conn.execute(
            "SELECT 1 FROM input_requests WHERE task_id = ? AND status = 'pending'", (task_id,)
        ).fetchone():
            raise rejected("仍有待答输入请求", reason="pending_input")
        return [
            EventDraft(
                type="task.user_accepted",
                task_id=task_id,
                revision=int(row["revision"]),
                data={"transition": "T22", "user_source": source},
            )
        ]

    return _cmd(env, "user_accept", inp, build)


@tool(
    "user_reject",
    "orchestrator",
    "user",
    sync_after=True,
    description="用户退回（T23，revision+1）",
)
def user_reject(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    source_in = mapping(inp, "user_source")
    reason = text(inp, "reason")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        require_status(row, "done")
        source = guards.g_user(
            source_in,
            task_id=task_id,
            revision=int(row["revision"]),
            kind="reject",
            role=env.caller.role,
        )
        return [
            EventDraft(
                type="task.user_rejected",
                task_id=task_id,
                revision=int(row["revision"]) + 1,
                data={
                    "transition": "T23",
                    "revision": int(row["revision"]) + 1,
                    "reason": reason,
                    "user_source": source,
                },
            )
        ]

    return _cmd(env, "user_reject", inp, build)


@tool("task_cancel", "orchestrator", "user", sync_after=True, description="用户取消（T25）")
def task_cancel(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    source_in = mapping(inp, "user_source")
    worker_stopped = flag(inp, "worker_stopped")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        if row["status"] not in (
            "intake",
            "waiting_dependency",
            "ready",
            "dispatching",
            "in_progress",
            "waiting_user",
            "paused",
            "verifying",
            "done",
        ):
            raise rejected("当前状态不能取消", reason="invalid_state", status=row["status"])
        source = guards.g_user(
            source_in,
            task_id=task_id,
            revision=int(row["revision"]),
            kind="cancel",
            role=env.caller.role,
        )
        phases = {
            str(r["attempt"]): str(r["phase"])
            for r in ctx.conn.execute(
                "SELECT attempt, phase FROM attempts WHERE task_id = ?", (task_id,)
            )
        }
        unsettled = [a for a, p in phases.items() if p in ("starting", "standby")]
        if unsettled:
            raise rejected(
                "创建中的会话须先对账，待命会话须先处置（attempt_update closed / replaced）",
                reason="attempt_unsettled",
                attempts=unsettled,
            )
        live = [a for a, p in phases.items() if p == "live"]
        if live and not worker_stopped:
            raise rejected("活动的 worker 须先停止", reason="worker_not_stopped", attempts=live)
        if ctx.conn.execute(
            "SELECT 1 FROM integrations WHERE task_id = ? AND status IN ('started', 'conflict')",
            (task_id,),
        ).fetchone():
            raise rejected("进行中的集成须先撤回", reason="integration_active")
        released = loads(row["resources"], []) if worker_stopped or not live else []
        return [
            EventDraft(
                type="task.cancelled",
                task_id=task_id,
                revision=int(row["revision"]),
                data={"transition": "T25", "user_source": source, "released_resources": released},
            )
        ]

    return _cmd(env, "task_cancel", inp, build)


@tool("task_archive", "orchestrator", description="归档已取消的任务（T26）")
def task_archive(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    source_in = mapping(inp, "user_source")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        require_status(row, "cancelled")
        if ctx.conn.execute(
            "SELECT 1 FROM follow_ups WHERE task_id = ? AND status = 'open' LIMIT 1", (task_id,)
        ).fetchone():
            # An archived task does not change (DN002 §8): its follow-ups are decided first.
            raise rejected(
                "任务还有 open 的 follow-up：先转为任务或驳回，再归档（DN036 §1）",
                reason="follow_ups_open",
            )
        source = guards.g_user(
            source_in, task_id=task_id, revision=int(row["revision"]), kind="archive"
        )
        return [
            EventDraft(
                type="task.archived",
                task_id=task_id,
                revision=int(row["revision"]),
                data={"transition": "T26", "user_source": source},
            )
        ]

    return _cmd(env, "task_archive", inp, build)


@tool("dependency_invalidate", "orchestrator", description="依赖失效且 worker 已停止（T16）")
def dependency_invalidate(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    worker_stopped = flag(inp, "worker_stopped")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        require_status(row, "dispatching", "in_progress", "waiting_user", "verifying")
        problems = guards.dependency_problems(ctx.conn, task_id, guards.invalidated(ctx.conn))
        if not problems:
            raise rejected("依赖仍然满足", reason="dependencies_ok")
        current = current_attempt(ctx.conn, task_id)
        if current is not None and current["phase"] == "starting":
            raise rejected("会话创建结果未知，先对账", reason="reconcile_first")
        if current is not None and current["phase"] == "live" and not worker_stopped:
            raise rejected("worker 须先收到通知并停止", reason="worker_not_stopped")
        released = (
            loads(row["resources"], [])
            if worker_stopped or current is None or current["phase"] != "live"
            else []
        )
        return [
            EventDraft(
                type="dependency.invalidated",
                task_id=task_id,
                revision=int(row["revision"]),
                data={
                    "transition": "T16",
                    "dependencies": problems,
                    "released_resources": released,
                },
            )
        ]

    return _cmd(env, "dependency_invalidate", inp, build)


@tool("resource_release", "orchestrator", description="核实停止后释放独占资源")
def resource_release(inp: Mapping[str, Any], env: ToolEnv) -> Command:
    task_id = text(inp, "task_id")
    resources = strings(items(inp, "resources"), "resources")
    evidence = text(inp, "evidence")

    def build(ctx: CommitContext) -> list[EventDraft]:
        row = task(ctx.conn, task_id)
        if row["status"] in ("dispatching", "in_progress", "waiting_user", "verifying"):
            raise rejected("占用名额的任务不能单独释放资源", reason="invalid_state")
        held = {
            r["resource"]
            for r in ctx.conn.execute(
                "SELECT resource FROM resource_claims WHERE owner_task = ? AND status = 'held'",
                (task_id,),
            )
        }
        missing = [r for r in resources if r not in held]
        if missing:
            raise rejected("任务没有占用这些资源", reason="not_held", resources=missing)
        return [
            EventDraft(
                type="resource.released",
                task_id=task_id,
                revision=int(row["revision"]),
                data={"resources": resources, "evidence": evidence},
            )
        ]

    return _cmd(env, "resource_release", inp, build)
