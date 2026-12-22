# JSON payloads from the host are walked generically; unknown-type reports carry no signal.
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false
"""The tsw MCP server (DN011): stdio, newline-delimited JSON-RPC 2.0, standard library only.

Each session starts its own server process. The tools a session sees depend on its role
(:mod:`tsw.host.identity`), resolved again on every call so that a session bound during the
conversation gets the worker tools at once. Write tools go through the same registry and runner
as ``tsw tool run``; the server adds no rules of its own beyond role and task scoping.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import sys
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import IO, Any, cast

from tsw import __version__, confedit, guidance, lease
from tsw.commands import Command, CommitContext
from tsw.config import EffectiveConfig, lease_minutes, load_config
from tsw.context import ContextService, Reader
from tsw.context.index import index_path, read_card
from tsw.errors import ErrorCode, TswError, rejected
from tsw.events import EventDraft, utc_now
from tsw.home import Home, open_home, workdir_path
from tsw.host import binding as binding_mod
from tsw.host import inbox as inbox_mod
from tsw.host import stage_file as stage_file_mod
from tsw.host import update_notice
from tsw.host.identity import (
    HOST_ENV,
    SESSION_ENV,
    Identity,
    call_identity,
    env_identity,
    listing_identity,
    meta_hosts,
    resolve,
    within,
)
from tsw.host.maintenance import Maintenance
from tsw.host.version import runtime as runtime_info
from tsw.ledger import Ledger
from tsw.machine import candidates as candidates_mod
from tsw.machine import chat_watch as watch_mod
from tsw.machine import issue_scan as issue_scan_mod
from tsw.machine import routine as routine_mod
from tsw.machine import spares as spares_mod
from tsw.machine.ask_user import MAX_OPTION_CHARS, MAX_OPTIONS, options, user_channels
from tsw.machine.base import REGISTRY, Caller, text
from tsw.machine.config_tools import CONFIG_TOOLS
from tsw.machine.model import current_attempt, loads, row_dict
from tsw.machine.runner import run_tool
from tsw.machine.schemas import SCHEMAS, SOURCE
from tsw.plugins import registry, words
from tsw.plugins.api import CallIdentity, HostCaps
from tsw.plugins.words import w
from tsw.review import models as reviewer_models
from tsw.review import selection
from tsw.review import threads as review_threads
from tsw.review.jobs import Jobs
from tsw.review.run import require_no_job, review_guard
from tsw.storage.fs import FsStorage, atomic_write
from tsw.tasks import task_row

# Protocol revisions this server implements (tools only, no batching), newest first. A client
# asking for another revision gets the newest one and decides whether to continue.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
EMPTY: dict[str, Any] = {"type": "object", "properties": {}}
# What a listing depends on: role, pending worker, task, attempt.
ListKey = tuple[str, bool, str | None, str | None]
INVALID_REQUEST = -32600
POLL_ENV = "TSW_MCP_POLL_SECONDS"
POLL_SECONDS = 2.0  # how often an idle session checks whether its role changed
MAX_QUESTION_CHARS = 500
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

# Read and lease tools that only the MCP surface offers; the state-machine tools come from the
# registry. Keys are tool names, values (roles, description, input schema).
HOST_TOOLS: dict[str, tuple[tuple[str, ...], str, dict[str, Any]]] = {
    "whoami": (
        ("orchestrator", "worker", "routine", "spare", "revoked", "none"),
        "调用者的角色、任务、attempt 与可写路径",
        EMPTY,
    ),
    "task_read": (
        ("orchestrator", "worker"),
        "读取任务（worker 只能读授权读取集合中的任务）：含 self_review（override、mode、source）、"
        "follow_ups、follow_up_of、"
        "preference_candidates 与 preference_scan（任务结束时的偏好候选，DN045）",
        {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
    ),
    "task_list": (("orchestrator",), "列出任务", EMPTY),
    "inbox": (("orchestrator",), "未处理的可回传事件（worker 提交、提问、预算用完等）", EMPTY),
    "inbox_ack": (
        ("orchestrator",),
        "确认已处理的可回传事件",
        {
            "type": "object",
            "properties": {"sequences": {"type": "array", "items": {"type": "integer"}}},
            "required": ["sequences"],
        },
    ),
    "attention": (
        ("orchestrator",),
        (
            "只读自检：待判断、待答复、需对账、需停止、stale、待启动、因仓库 code 任务上限等待、"
            "待核验、暂停、待处理的 follow-up；持有租约时按 update.check 在后台检查新版本，"
            "有带新版本说明的可更新版本时给一次 update 项（DN030 §3.2）"
        ),
        EMPTY,
    ),
    "lease_status": (("orchestrator",), "调度租约状态", EMPTY),
    "routine_board": (
        ("routine",),
        "例行表中这次要执行的例行项与维护动作（DN019 §3）：逐行执行，原样转发结果",
        EMPTY,
    ),
    "lease_acquire": (
        ("orchestrator",),
        "领取或续期调度租约（本会话）；让出过租约的会话只在用户要求时调用",
        EMPTY,
    ),
    "lease_release": (
        ("orchestrator",),
        "让出本会话持有的调度租约（用户要求换主会话时）：另一个主会话随后可直接领取，"
        "本会话之后只读运行，会话开始时不再自动领回（DN010 §4）",
        EMPTY,
    ),
    "config_show": (
        ("orchestrator",),
        "有效配置、每个值的来源、校验问题，以及配置文件的 sha256"
        "（config_change 的 user_source 要用）",
        EMPTY,
    ),
    "reviewer_models": (
        ("orchestrator",),
        "只读：评审器在本机可用的模型与推理强度、当前配置与 config_change 的写法（DN041）；"
        "用户要更换评审器、评审模型或推理强度时先调用，把选项交给用户选",
        {
            "type": "object",
            "properties": {
                "reviewer": {
                    "type": "string",
                    "enum": ["codex-app-server", "claude-headless", "copilot-cli"],
                    "description": "评审器；缺省为当前配置的",
                }
            },
        },
    ),
    "config_history": (
        ("orchestrator",),
        "配置修改记录；给出 change_id 时返回该次修改前后的全文",
        {"type": "object", "properties": {"change_id": {"type": "string"}}},
    ),
    "home_backup": (
        ("orchestrator",),
        "在线备份数据目录到外部的新目录或空目录（tsw backup）",
        {
            "type": "object",
            "properties": {"dest": {"type": "string", "description": "数据目录之外的绝对路径"}},
            "required": ["dest"],
        },
    ),
    "ledger_audit": (("orchestrator",), "全量审计账本摘要链与投影（只读）", EMPTY),
    "ledger_rebuild": (
        ("orchestrator",),
        "先全量审计，再从账本重建投影与派生文件（tsw ledger rebuild）",
        EMPTY,
    ),
    "update_record": (
        ("orchestrator",),
        "记录一次自我更新的结果（DN030 §1）：起点与终点提交、类别、已做的动作、验证结果、"
        "未完成项与需要用户做的事；记 maintenance.performed（kind: host_update）",
        {
            "type": "object",
            "properties": {
                "from": {"type": "string", "description": "update-plan 的起点提交"},
                "to": {"type": "string", "description": "更新到的提交"},
                "categories": {"type": "array", "items": {"type": "string"}},
                "actions": {"type": "array", "items": {"type": "string"}},
                "pending": {"type": "array", "items": {"type": "string"}},
                "user_steps": {"type": "array", "items": {"type": "string"}},
                "verified": {
                    "type": "boolean",
                    "description": "生效后再运行 update-plan，pending 为空且运行时为终点提交",
                },
                "notes": {"type": "string"},
            },
            "required": ["from", "to"],
        },
    ),
    "import_orchestrator_agent": (
        ("orchestrator",),
        "导入 orchestrator-agent 历史（DN005）；dry_run 只演练，正式导入须先同参数演练并附用户原话",
        {
            "type": "object",
            "properties": {
                "snapshot": {"type": "string", "description": "export-snapshot 写出的快照目录"},
                "dry_run": {"type": "boolean"},
                "renumber_local": {"type": "array", "items": {"type": "string"}},
                "exclude": {"type": "array", "items": {"type": "string"}},
                "user_source": {
                    **SOURCE,
                    "description": "正式导入必填；target 为 "
                    '["import", "orchestrator-agent", "authorize"]',
                },
            },
            "required": ["snapshot"],
        },
    ),
    "context_catalog": (
        ("orchestrator", "worker"),
        "检索任务卡片（DN043 §2.3）：先在同仓库 / 项目范围查，缺口再扩大到 global；点名任务"
        "（task_ids 或查询中的任务 ID）与其硬依赖总在 pinned 中；看 next_offset 判断是否还有更多",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "查询词：模块、接口、现象、方案名等"},
                "scope": {"enum": ["repo", "project", "global"]},
                "repo": {"type": "string", "description": "仓库名或别名（scope=repo）"},
                "project": {"type": "string", "description": "项目（scope=project）"},
                "task_ids": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer"},
                "offset": {"type": "integer"},
                "reason": {"type": "string", "description": "global 范围时写明为何扩大"},
            },
        },
    ),
    "context_read": (
        ("orchestrator", "worker"),
        "读取入围任务的指定部分（只读，记 context.read）：必须写明理由；超过 context.max_chars "
        "时按 next_offset 分页",
        {
            "type": "object",
            "properties": {
                "task_ids": {"type": "array", "items": {"type": "string"}},
                "part": {
                    "enum": [
                        "spec",
                        "brief",
                        "report",
                        "reviews",
                        "decisions",
                        "outputs",
                        "follow_ups",
                        "requests",
                    ]
                },
                "reason": {"type": "string", "description": "为什么需要读这一部分"},
                "offset": {"type": "integer"},
            },
            "required": ["task_ids", "part", "reason"],
        },
    ),
    "context_search": (
        ("orchestrator", "worker"),
        "全文检索任务书、报告、决定、评审、follow-up 与问答（FTS5 trigram），返回片段与出处；"
        "卡片召回不到时使用（记 context.read）",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "scope": {"enum": ["repo", "project", "global"]},
                "repo": {"type": "string"},
                "project": {"type": "string"},
                "limit": {"type": "integer"},
                "reason": {"type": "string"},
            },
            "required": ["query"],
        },
    ),
    "context_decisions": (
        ("orchestrator", "worker"),
        "检索用户既有决定与长期偏好（DN044 §1）：每条标出类型、范围、是否已被替代或撤销与能否作为"
        "依据；受理与派发前以 kind=standing、scope=repo、不写 query 列全能到达任务的长期偏好"
        "（DN044 §1.1）",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "主题词（不写时列出范围内全部）"},
                "kind": {
                    "enum": ["standing", "task", "one_time", "candidate"],
                    "description": "只要某一类：standing 长期偏好、task 任务决定、"
                    "one_time 一次性授权、candidate 偏好候选（不能作为依据，DN045）",
                },
                "scope": {"enum": ["global", "repo", "task"]},
                "repo": {"type": "string"},
                "project": {
                    "type": "string",
                    "description": "scope=repo 时一并列出该项目范围的偏好",
                },
                "task_id": {"type": "string"},
                "limit": {"type": "integer"},
                "offset": {"type": "integer"},
            },
        },
    ),
    "context_task": (
        ("orchestrator", "worker"),
        "一个任务的完整过程（只读）：attempt、评审轮次与意见、决定、问答、follow-up、产出与事件时间线",
        {"type": "object", "properties": {"task_id": {"type": "string"}}},
    ),
    "preference_sources": (
        ("orchestrator", "worker"),
        "任务结束时搜集偏好候选的材料（只读，DN045）：本任务账本中的用户原话（M-…、"
        "E<序号>、goal@r<n>）、能到达本仓库的现行偏好、已有候选、搜集状态，以及给子代理的 prompt"
        "（原样交给 Agent 工具）；worker 缺省为本任务",
        {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "report_path": {
                    "type": "string",
                    "description": "报告草稿的路径（只作线索，子代理自己读）",
                },
            },
        },
    ),
    "context_rebuild": (
        ("orchestrator",),
        "丢弃并重建检索索引 cache/context.sqlite（tsw context rebuild）：不改变账本与投影",
        EMPTY,
    ),
    "review_run": (
        ("worker",),
        "异步启动自评审（DN004）：返回 job_id，用 review_status 续查；"
        "评审器由 tsw 启动，结果由 tsw 读回并记账。仅 review.failed 用 retry_of 重试",
        {
            "type": "object",
            "properties": {
                "head": {"type": "string", "description": "评审的 HEAD；git 执行目录默认取 HEAD"},
                "base": {"type": "string", "description": "评审范围的起点（base..HEAD）"},
                "notes": {"type": "string", "description": "已执行的验证命令与结果摘要等说明"},
                "retry_of": {"type": "string", "description": "本轮失败的 job_id，沿用落账范围"},
                "repos": {
                    "type": "object",
                    "description": "附加仓库的评审范围（DN039 §2）：{仓库 id: {head, base}}；"
                    "缺省时每个有 worktree 的附加仓库取它的 HEAD 与分叉点",
                    "additionalProperties": {
                        "type": "object",
                        "properties": {"head": {"type": "string"}, "base": {"type": "string"}},
                    },
                },
            },
        },
    ),
    "review_status": (
        ("worker",),
        "立即续查本 attempt 最新异步自评审。starting/running 按 poll_after_seconds 再查，"
        "completed 读回结论，failed 核对 outcome；不启动、不重试",
        {
            "type": "object",
            "properties": {"job_id": {"type": "string", "description": "可省略，指定时核对作业"}},
        },
    ),
    "present_question": (
        ("orchestrator",),
        "主会话展示非阻塞选项卡片，不等待或记录答复。问题和选项均为单行，点击发送选项原文。"
        "随后用普通回复写出问题与选项并结束本轮。",
        {
            "type": "object",
            "properties": {
                "question": {"type": "string", "minLength": 1, "maxLength": MAX_QUESTION_CHARS},
                "options": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_OPTIONS,
                    "uniqueItems": True,
                    "items": {"type": "string", "minLength": 1, "maxLength": MAX_OPTION_CHARS},
                },
            },
            "required": ["question", "options"],
        },
    ),
    "stage_file": (
        ("orchestrator", "worker"),
        "把要给用户看的文件（及 Markdown/HTML 引用的相对图片与样式）安全同步到本会话的 files/ "
        "目录并返回双链接（CP029 §2，仅声明 session_files 的宿主可用）：第一个相对链接供本机 "
        "App 左键直开，第二个本机路径链接供 workdeck 门户自动改写打开；主会话自动按来源目录落入"
        "隔离命名空间子目录（如 runs/<任务>/<attempt>/ 落入 <任务>-<attempt>/）避免多任务同名"
        "相对资源覆盖；worker 传入 worktree 中的文件时自动镜像到 work/<任务>/<attempt>/ 顶层",
        {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "源文件路径（绝对路径，或相对会话目录 / 执行目录 / 数据目录）",
                },
                "name": {
                    "type": "string",
                    "description": "可选：目标单段文件名（不含路径分隔符；主会话仍放入对应的"
                    "隔离命名空间子目录中）",
                },
            },
            "required": ["path"],
        },
    ),
}


# What a retried call (the same command_id) gives back: the ledger returns the first call's events,
# not what the tool built around them, so the parts the caller acts on are read from the events
# (DN038, PR #95).
RESTORED = {
    "spare_start": (
        "spare_id",
        "session_name",
        "title",
        "prompt",
        "background",
        "model",
        "effort",
        "permission_mode",
    ),
    "spare_moved": ("start_message",),
    "issue_claim": (
        "status",
        "host",
        "repo",
        "repository",
        "number",
        "claim_id",
        "comment_id",
        "comment_url",
        "account",
        "task_id",
    ),
}


def _present_question(args: Mapping[str, Any]) -> dict[str, Any]:
    question = text(args, "question")
    choices = options(args)
    if len(question) > MAX_QUESTION_CHARS or question.splitlines() != [question]:
        raise rejected(
            f"问题须为单行，至多 {MAX_QUESTION_CHARS} 个字符",
            reason="invalid_input",
            field="question",
        )
    labels = [choice.strip() for choice in choices]
    if (
        not labels
        or len(set(labels)) != len(labels)
        or any(choice.splitlines() != [choice] for choice in choices)
    ):
        raise rejected("请给出互不重复的单行选项", reason="invalid_input", field="options")
    return {"question": question.strip(), "options": labels}


def _restore_output(name: str, out: dict[str, Any]) -> None:
    events: list[dict[str, Any]] = list(out.get("events") or [])
    if not events:
        return
    data: dict[str, Any] = dict(events[0].get("data") or {})
    for key in RESTORED.get(name, ()):
        if key in data:
            out.setdefault(key, data[key])
    if name == "attempt_start" and events[0].get("type") == "attempt.start_requested":
        if "worker" in data:
            out.setdefault("worker", data["worker"])
        elif data.get("worker_model") or data.get("worker_effort"):
            out.setdefault(
                "worker",
                {
                    **({"model": data["worker_model"]} if data.get("worker_model") else {}),
                    **({"effort": data["worker_effort"]} if data.get("worker_effort") else {}),
                },
            )
    if name == "attempt_start" and data.get("spare"):
        out.setdefault("spare_id", data["spare"])
        out.setdefault("session_id", data.get("spare_session"))
        out.setdefault("generation", data.get("generation"))
        out.setdefault("claim_message", data.get("claim_message"))
        out.setdefault("target", data.get("spare_target"))
        out.setdefault("title_base", data.get("title_base"))
        if "spare_running" in data:
            out.setdefault("running", data["spare_running"])
    elif name == "attempt_start" and events[0].get("type") == "attempt.dispatch_abandoned":
        out.setdefault("abandoned", True)
        out.setdefault("reason", data.get("reason"))
        if "unverified" in data:
            out.setdefault("unverified", data["unverified"])


class Server:
    def __init__(self, home: Home, env: Mapping[str, str], cwd: Path) -> None:
        self.home = home
        self.env = dict(env)
        self.cwd = cwd
        # The session a meta host (Codex) named in the call being handled (T369): per thread, so
        # the idle poll keeps using the server's own environment.
        self._caller = threading.local()
        self.machine = lease.this_machine()
        self.listed: ListKey | None = None  # identity at tools/list
        self._listed_lock = threading.Lock()
        self._marker: tuple[tuple[str, int, int], ...] | None = None
        # The product commit this server loaded: a self-update's starting point (DN030 §2).
        self.runtime = runtime_info(self.env)

    # ------------------------------------------------------------------ context

    def _config(self) -> EffectiveConfig:
        return load_config(self.home)

    def _ledger(self, config: EffectiveConfig) -> Ledger:
        if not config.valid:
            return Ledger(self.home, machine=self.machine)
        storage = FsStorage(
            self.home, segment_max_bytes=int(config.get("ledger.segment_max_mb")) << 20
        )
        return Ledger(
            self.home,
            storage,
            checkpoint_every=int(config.get("ledger.checkpoint_every")),
            machine=self.machine,
        )

    def _env_identity(self) -> CallIdentity | None:
        """The session the host names in this server's own environment (a host whose plugin
        reads it, DN049 §3.3: Copilot's ``COPILOT_AGENT_SESSION_ID``), if any."""
        return env_identity(self.env)

    def caller_env(self) -> Mapping[str, str]:
        """The environment identity is resolved from: with the session the host named in the
        current call (T369, CX011) or in the server's environment, else the server's own."""
        per_call = getattr(self._caller, "env", None)
        if per_call:
            return per_call
        found = self._env_identity()
        return {**self.env, SESSION_ENV: found.session_id} if found is not None else self.env

    def caller_cwd(self) -> Path:
        """The session's directory: the one the host names for the call, else the server's."""
        per_call = getattr(self._caller, "cwd", None)
        if per_call is not None:
            return per_call
        found = self._env_identity()
        return found.cwd if found is not None and found.cwd is not None else self.cwd

    def meta_host(self) -> bool:
        """Registered for a host that names the session per call, and started without one."""
        return (
            not self.env.get(SESSION_ENV)
            and self.env.get(HOST_ENV) in meta_hosts()
            and self._env_identity() is None
        )

    def identity(self, *, timeout: float = 30) -> Identity:
        storage = FsStorage(self.home, lock_timeout=timeout)
        with Ledger(self.home, storage, machine=self.machine).view() as conn:
            return resolve(conn, self.home, self.caller_env(), self.caller_cwd())

    def listed_identity(self) -> Identity:
        """Who the tool list is for: as :meth:`identity`, but a meta host's list follows the
        place, since no call has named the session yet (T369)."""
        if not self.meta_host():
            return self.identity()
        with Ledger(self.home, machine=self.machine).view() as conn:
            return listing_identity(conn, self.home, self.cwd)

    def tools(self, who: Identity) -> list[dict[str, Any]]:
        # A session started for an attempt that is not bound yet sees the worker's tools from
        # its first listing (hosts may never ask again); calls still wait for the binding.
        role = (who.pending_role or "worker") if who.pending else who.role
        config = self._config()
        with words.using_config(config):
            listed = words.fill_all(self._listed(role, words.current().capabilities()))
        return _with_host_fields(listed, config)

    def _listed(self, role: str, caps: HostCaps) -> list[dict[str, Any]]:
        listed: list[dict[str, Any]] = []
        for name, (roles, description, schema) in HOST_TOOLS.items():
            if name == "stage_file" and not caps.session_files:
                continue
            if name == "present_question" and not caps.message_questions:
                continue
            if role in roles:
                listed.append({"name": name, "description": description, "inputSchema": schema})
        if role in ("orchestrator", "worker", "routine"):
            for name, spec in sorted(REGISTRY.tools.items()):
                if role in spec.roles:
                    listed.append(
                        {
                            "name": name,
                            "description": spec.description,
                            "inputSchema": SCHEMAS[name],
                        }
                    )
            if role == "orchestrator":
                listed.append(
                    {
                        "name": "sync",
                        "description": "系统规则：依赖传播与自动归档",
                        "inputSchema": SCHEMAS["sync"],
                    }
                )
        return listed

    # ------------------------------------------------------------------ calls

    def _may_bind(self, who: Identity) -> bool:
        """A session no role claims yet, or one that resolves as the main session only because
        it was started in the data directory (a host without ``open_existing_dir``) and does not
        hold the scheduling lease, may name a binding mark (DN049 §3.3)."""
        if who.pending:
            return False
        if who.role == "none":
            return True
        if who.role != "orchestrator":
            return False
        with Ledger(self.home, machine=self.machine).view() as conn:
            return lease.orchestrator_session(conn) != who.session_id

    def _bind_mark(self, who: Identity, binding: str) -> Identity:
        """A session names the binding mark its prompt carried (``tsw.host.binding``)."""
        session = who.session_id
        if not session:
            raise rejected("没有会话 ID，不能关联绑定标记", reason="no_session")
        binding_mod.name(Ledger(self.home, machine=self.machine), session, binding, "whoami")
        return self.identity()

    def _confirm_deliveries(self, who: Identity, *, timeout: float = 30) -> None:
        """A worker's call confirms what was delivered to its session (DN049 §3.9): only for
        hosts that may lose an accepted message, which keep their deliveries until then."""
        if who.role != "worker" or not who.task_id or not who.attempt:
            return
        task_id, attempt_id = who.task_id, who.attempt
        ledger = Ledger(self.home, FsStorage(self.home, lock_timeout=timeout), machine=self.machine)
        try:
            with ledger.view() as conn:
                open_ops = [
                    str(r["operation_id"])
                    for r in conn.execute(
                        "SELECT operation_id FROM deliveries WHERE task_id = ? AND attempt = ? "
                        "AND confirmed_at IS NULL",
                        (task_id, attempt_id),
                    )
                ]
        except sqlite3.OperationalError:  # a projection from before deliveries
            return
        if not open_ops:
            return

        def build(ctx: CommitContext) -> list[EventDraft]:
            del ctx
            return [
                EventDraft(
                    type="attempt.delivery_confirmed",
                    task_id=task_id,
                    attempt=attempt_id,
                    data={"attempt": attempt_id, "operations": open_ops},
                )
            ]

        with contextlib.suppress(TswError):
            ledger.commit(
                Command(
                    actor={"role": "worker", "session_id": who.session_id},
                    input={"op": "delivery_confirmed", "operations": open_ops},
                    build=build,
                )
            )

    def call(self, name: str, args: Mapping[str, Any]) -> Any:
        timeout = 1 if name in ("review_run", "review_status") else 30
        who = self.identity(timeout=timeout)
        names = {tool["name"] for tool in self.tools(who)}
        if name not in names:
            raise rejected("当前角色不能使用该工具", reason="role_denied", role=who.role, tool=name)
        if name == "whoami":
            binding = args.get("binding")
            if isinstance(binding, str) and binding and self._may_bind(who):
                who = self._bind_mark(who, binding)
            self._confirm_deliveries(who)
            with Ledger(self.home, machine=self.machine).view() as conn:
                # Where a worker or the routine session sends its wake-up message (DN010 §3).
                target = lease.orchestrator_session(conn)
            return {**who.to_dict(), "orchestrator_session": target, "runtime": self.runtime}
        self._confirm_deliveries(who, timeout=timeout)
        if who.pending and who.pending_role == "spare":
            raise rejected(
                "备用会话还没有对账：等主会话 spare_reconcile 后再调用",
                reason="not_bound",
                spare_id=who.spare_id,
            )
        if who.pending and who.pending_role == "routine":
            raise rejected(
                "例行会话还没有绑定：等主会话完成绑定（routine_bind）后再调用",
                reason="not_bound",
                generation=who.attempt,
            )
        if who.pending:
            raise rejected(
                "本会话还没有绑定到 attempt：等主会话完成绑定（attempt_reconcile）后再调用",
                reason="not_bound",
                task_id=who.task_id,
                attempt=who.attempt,
            )
        config = self._config()
        ledger = self._ledger(config)
        if name in ("review_run", "review_status"):
            handed = sorted(k for k in ("round", "result", "error", "agent_id") if k in args)
            if handed:
                # T325's subagent reviewer handed its answer back; that path is gone (DN004 §3.2):
                # say so instead of quietly starting a round.
                raise rejected(
                    "review_run 不再接受交回的评审结果：评审器由 tsw 启动并读回结果",
                    reason="handback_removed",
                    fields=handed,
                )
            jobs = Jobs(
                self.home, self.caller_env(), self.caller_cwd(), self.machine, timeout=timeout
            )
            if name == "review_status":
                return jobs.status(_opt_str(args, "job_id"))
            return jobs.start(
                head=_opt_str(args, "head"),
                base=_opt_str(args, "base"),
                notes=_opt_str(args, "notes"),
                repos=_repos_arg(args),
                retry_of=_opt_str(args, "retry_of"),
            )
        if name in HOST_TOOLS:
            return self._host_tool(name, args, who, config, ledger)
        if who.role == "worker":
            if not who.cwd_consistent:
                raise rejected(
                    "会话目录与 attempt 的执行目录不一致，拒绝写工具", reason="cwd_mismatch"
                )
            args = {"task_id": who.task_id, **args}
            if args["task_id"] != who.task_id:
                raise rejected(
                    "worker 只能操作自己的任务", reason="task_scope", task_id=args["task_id"]
                )
        caller = Caller(role=who.role, session_id=who.session_id, machine=self.machine)
        # Configuration tools must be able to repair an invalid configuration (DN003 §7.1).
        usable = config if name in CONFIG_TOOLS else config.require_valid()
        teams_read: dict[str, Any] | None = None
        if (
            name == "routine_run"
            and who.role == "routine"
            and args.get("job_id") == routine_mod.TEAMS_REPLIES
        ):
            args, teams_read = self._teams_read(args, ledger)
        watch_read: dict[str, Any] | None = None
        if (
            name == "routine_run"
            and who.role == "routine"
            and args.get("job_id") == watch_mod.CHAT_WATCH
        ):
            args, watch_read = self._watch_read(args, ledger)
        issue_read: dict[str, Any] | None = None
        if (
            name == "routine_run"
            and who.role == "routine"
            and args.get("job_id") == issue_scan_mod.ISSUE_SCAN
        ):
            args, issue_read = self._issue_read(args, ledger, usable)
        # Which spare sessions the host runs (DN038): read here, where the host's session
        # registry is, and handed to the state machine without changing the request, so a retry
        # of the same command_id is answered from the ledger first (review r2 F5).
        hint = (
            spares_mod.HOST_POOL.set(self._spare_hosts(ledger, usable))
            if name in ("task_dispatch", "attempt_start") and args.get("spare")
            else None
        )
        try:
            if name == "issue_claim" and who.role == "orchestrator":
                with ledger.storage.writer():
                    args = {
                        **args,
                        "_claim": issue_scan_mod.prepare_claim(
                            ledger, usable, caller, args, self.env
                        ),
                    }
                    out = run_tool(ledger, usable, caller, name, dict(args))
            elif name in ("review_start", "review_complete", "review_fail"):
                with review_guard(self.home, who):
                    require_no_job(ledger, who)
                    out = run_tool(ledger, usable, caller, name, dict(args))
            else:
                out = run_tool(ledger, usable, caller, name, dict(args))
        finally:
            if hint is not None:
                spares_mod.HOST_POOL.reset(hint)
        if out.get("duplicate"):
            _restore_output(name, out)
        archived = review_threads.after_tool(self.home, name, out)
        if archived is not None:
            out["review_threads"] = archived  # DN042: after the submission is recorded
        if who.role == "worker":
            wake = self._wake(out, ledger, usable)
            if name == "spare_moved" and out.get("events"):
                wake = self._moved_wake(out, ledger)
            if wake is not None:
                out["wake"] = wake
        if name == "task_dispatch":
            self._prepare_workdir(out)
        if name == "attempt_start" and not args.get("spare"):
            self._session_dir(out, ledger)
        if name == "spare_start" and out.get("events"):
            # The app refuses a cwd spelled differently from the folder on disk.
            folder = out["events"][0]["data"]["workdir"]
            out["cwd"] = os.path.realpath(self.home.root / str(folder))
        if name == "routine_start" and out.get("events"):
            # The app refuses a cwd spelled differently from the folder on disk.
            out["cwd"] = os.path.realpath(self.home.root / routine_mod.WORKDIR)
        if name == "routine_disarmed" and out.get("events"):
            self._note_disarm(out)
            out["forward"] = self._disarmed_forward(out, ledger, usable)
        if name == "routine_run":
            job_id = str(args.get("job_id") or "")
            if issue_read is not None:
                out["_issue_repo"] = issue_read["entry"]["repo"]
                out["_issue_truncated"] = bool(
                    (issue_read.get("result") or {}).get("truncated_pages")
                )
            out["forward"] = self._forward(job_id, out, ledger, usable)
            out.pop("_issue_repo", None)
            out.pop("_issue_truncated", None)
            if teams_read is not None:
                alert, step = self._teams_after(teams_read, ledger, out)
                if alert is not None and not out["forward"].get("send"):
                    out["forward"] = alert
                following = routine_mod.run_next(
                    teams_read["chat_id"], step, str(config.get("plugins.host_integration"))
                )
                if following is not None:
                    out["next"] = following
            if watch_read is not None:
                alert, step = self._watch_after(watch_read, ledger)
                if alert is not None and not out["forward"].get("send"):
                    out["forward"] = alert
                following = routine_mod.watch_next(
                    str(watch_read["watch_id"]), step, str(config.get("plugins.host_integration"))
                )
                if following is not None:
                    out["next"] = following
            if issue_read is not None:
                alert = self._issue_after(issue_read, ledger)
                if alert is not None and not out["forward"].get("send"):
                    out["forward"] = alert
        return out

    @staticmethod
    def _wake(
        out: Mapping[str, Any], ledger: Ledger, config: EffectiveConfig
    ) -> dict[str, Any] | None:
        """The message that wakes the orchestrator after a worker recorded a reportable event:
        sent to whichever session holds the scheduling lease, not to the session that started
        the worker, which may have handed over since (DN010 §3, T254)."""
        found = [*(out.get("events") or []), *((out.get("sync") or {}).get("events") or [])]
        wanted = inbox_mod.reportable(config)
        reported = [e for e in found if e.get("type") in wanted]
        if not reported:
            return None
        if not config.get("scheduling.wake.worker_message_parent"):
            return {
                "send": False,
                "note": "配置关闭了 worker 的唤醒消息（scheduling.wake.worker_message_parent）："
                "回传已在账本中，主会话从 inbox 读取",
            }
        with ledger.view() as conn:
            target = lease.orchestrator_session(conn)
        if target is None:
            return {
                "send": False,
                "note": "没有主会话持有调度租约：回传已在账本中，下一个主会话领取租约后处理",
            }
        items = "、".join(
            f"{e.get('task_id') or ''} {e['type']}（事件 {e['sequence']}）".strip()
            for e in reported
        )
        return {
            "send": True,
            "session_id": target,
            "message": f"TaskSteward 回传：{items}。调用 inbox 处理。",
        }

    @staticmethod
    def _spare_hosts(ledger: Ledger, config: EffectiveConfig) -> dict[str, str]:
        """How the host holds each spare session attention keeps (not too old, within the
        target): running, checked still there, or waiting for the check (DN038, T380)."""
        with ledger.view() as conn:
            found = inbox_mod.spare_attention(conn, config)
        kept: list[dict[str, Any]] = list(found[0]["available"]) if found else []
        return {str(k["spare_id"]): str(k["host"]) for k in kept}

    def _moved_wake(self, out: Mapping[str, Any], ledger: Ledger) -> dict[str, Any]:
        """After a claimed spare session asked to move (DN038 step 4): the orchestrator
        sends the start message once the move took effect."""
        event = next(e for e in out["events"] if e.get("type") == "spare.moved")
        data = event.get("data") or {}
        with ledger.view() as conn:
            target = lease.orchestrator_session(conn)
        if target is None:
            return {
                "send": False,
                "note": "没有主会话持有调度租约：登记已在账本中，下一个主会话领取租约后处理",
            }
        task_id, attempt_id = data.get("task_id"), data.get("attempt")
        spare, session = data.get("spare_id"), self.caller_env().get(SESSION_ENV)
        if data.get("outcome") == "moved":
            body = (
                f"TaskSteward：{task_id} {attempt_id} 的备用会话 {spare} 已建好目录并"
                f"请求移到 {data.get('path')}（这一轮结束后生效）。等它这一轮结束后，"
                f"用 SendMessage 把下面这条消息原样发给它（会话 {session}）："
                f"\n{data.get('start_message')}\n发送后 inbox_ack 这条 spare.moved（事件 "
                f"{event.get('sequence')}）。"
            )
        else:
            body = (
                f"TaskSteward：{task_id} {attempt_id} 的备用会话 {spare} 没能建好目录或移动："
                f"{data.get('detail') or '（没有原文）'}。按 tsw-orchestrate skill 处理：停止使用"
                "它，任务按 T15 处理后留在待启动；处理后 inbox_ack 这条 spare.moved（事件 "
                f"{event.get('sequence')}）。"
            )
        return {"send": True, "session_id": target, "message": body}

    def _teams_read(
        self, args: Mapping[str, Any], ledger: Ledger
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """A ``teams-replies`` step before its script runs (DN019 §6, T286): the step tsw
        kept for the chat, what was fetched for it (as the routine session's PostToolUse hook kept
        it; what the session passed only when the hook kept nothing), checked. A step that failed
        its check runs the script on nothing."""
        chat_id = str(args.get("chat_id") or "")
        command_id = args.get("command_id")
        with ledger.view() as conn:
            job = next((j for j in routine_mod.teams_jobs(conn) if j["chat_id"] == chat_id), None)
            done = command_id is not None and (
                conn.execute(
                    "SELECT 1 FROM commands WHERE command_id = ?", (str(command_id),)
                ).fetchone()
                is not None
            )
        if job is None:
            return dict(args), None  # routine_run refuses the unknown row
        kept = routine_mod.load_cache(self.home)
        first = routine_mod.teams_command(kept, command_id)
        if first is not None and first.get("request") != routine_mod.request_key(args):
            raise rejected(
                "command_id 已用于内容不同的命令",
                reason="command_conflict",
                command_id=str(command_id),
            )
        if first is not None or done:
            # A retry of a step already run (with ledger events or none, review F5 to F8): the
            # first result comes back. The script runs on nothing (the ledger gives back the
            # events it recorded); nothing is taken, counted or moved on again.
            return {**args, "_fetched": None}, {"chat_id": chat_id, "replay": first or {}}
        steps = kept.get("teams_steps")
        step = steps.get(chat_id) if isinstance(steps, dict) else None
        if not isinstance(step, dict):
            step = routine_mod.first_step(chat_id)
        found, fetched = routine_mod.take_fetch(self.home, step.get("arguments"))
        if not found and "fetched" not in args:
            progress = {
                "failure": "没有取到这一步的结果：hook 没有记下工具结果，也没有 fetched",
                "page_done": False,
                "next": None,
            }
        else:
            fetched = fetched if found else args.get("fetched")
            checked = routine_mod.checked_messages(kept, job)
            progress = routine_mod.teams_progress(job, step, fetched, checked)
        run_args = {**args, "_fetched": fetched if progress["failure"] is None else None}
        return run_args, {
            "chat_id": chat_id,
            "job": job,
            "progress": progress,
            "command_id": command_id,
            "request": routine_mod.request_key(args),
        }

    def _watch_read(
        self, args: Mapping[str, Any], ledger: Ledger
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """A ``chat-watch`` step before its script runs (DN020): the page tsw kept for the
        watch, as the routine session's PostToolUse hook kept it (what the session passed only
        when the hook kept nothing), checked, and the new messages so far. Once the read is
        through, the script gets them (``_watch``) and records the notice. ``_watch`` only ever
        comes from here, never from the caller. A retry of a step already run (with ledger events
        or none) reads, takes and counts nothing again: the first result comes back."""
        args = {k: v for k, v in args.items() if k != "_watch"}
        watch_id = str(args.get("watch_id") or "")
        command_id = args.get("command_id")
        with ledger.view() as conn:
            row = watch_mod.watch(conn, watch_id)
            done = command_id is not None and (
                conn.execute(
                    "SELECT 1 FROM commands WHERE command_id = ?", (str(command_id),)
                ).fetchone()
                is not None
            )
            active = row is not None and watch_mod.inactive_reason(conn, row) is None
        if row is None:
            return args, None  # routine_run refuses the unknown row
        kept = routine_mod.load_cache(self.home)
        first = routine_mod.teams_command(kept, command_id)
        if first is not None and first.get("request") != routine_mod.request_key(args):
            raise rejected(
                "command_id 已用于内容不同的命令",
                reason="command_conflict",
                command_id=str(command_id),
            )
        if first is not None or done:
            return args, {"watch_id": watch_id, "replay": first or {}}
        steps = kept.get("watch_steps")
        step = steps.get(watch_id) if isinstance(steps, dict) else None
        if not isinstance(step, dict):
            step = watch_mod.first_step(str(row["chat_id"]))
        found, fetched = routine_mod.take_fetch(self.home, step.get("arguments"))
        if not active:
            progress: dict[str, Any] = {"failure": None, "next": None, "found": [], "ended": True}
        elif not found and "fetched" not in args:
            progress = {
                "failure": "没有取到这一步的结果：hook 没有记下工具结果，也没有 fetched",
                "next": None,
                "found": [],
            }
        else:
            progress = watch_mod.progress(row, step, fetched if found else args.get("fetched"))
        run_args = dict(args)
        if progress["failure"] is None and progress["next"] is None and not progress.get("ended"):
            run_args["_watch"] = {
                "found": progress["found"],
                "at_least": bool(progress.get("at_least")),
            }
        return run_args, {
            "watch_id": watch_id,
            "row": row,
            "progress": progress,
            "command_id": command_id,
            "request": routine_mod.request_key(args),
        }

    def _watch_after(
        self, watch_read: Mapping[str, Any], ledger: Ledger
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Keep where the watch's read is and count a failed read; the forward once a watched
        chat could not be read several times in a row, and the page to fetch next."""
        watch_id = str(watch_read["watch_id"])
        kept = routine_mod.load_cache(self.home)
        replay = watch_read.get("replay")
        if replay is not None:
            if "next" in replay:
                return replay.get("alert"), replay["next"]
            steps = kept.get("watch_steps")  # the record is lost: the step kept is the next one
            step = steps.get(watch_id) if isinstance(steps, dict) else None
            return None, step if isinstance(step, dict) else None
        progress = watch_read["progress"]
        row = watch_read["row"]
        now = utc_now()
        entry = routine_mod.note_watch_fetch(
            kept, row, progress["failure"], now, done=progress["next"] is None
        )
        steps = kept.get("watch_steps")
        steps = dict(steps) if isinstance(steps, dict) else {}
        step = progress["next"]
        if step is None:
            steps.pop(watch_id, None)
        else:
            steps[watch_id] = step
        kept["watch_steps"] = steps
        alert: dict[str, Any] | None = None
        if entry is not None:
            with ledger.view() as conn:
                alert = watch_mod.alert_forward(
                    conn, row, entry, routine_mod.orchestrator_session(conn, now)
                )
        routine_mod.note_teams_command(
            kept, watch_read.get("command_id"), watch_read.get("request"), step, alert
        )
        try:
            self.home.cache_dir.mkdir(parents=True, exist_ok=True)
            atomic_write(self.home.cache_dir / "routine.json", json.dumps(kept).encode("utf-8"))
        except OSError:  # a lost step only reads the watch again from its first page next time
            pass
        return alert, step

    def _teams_after(
        self, teams_read: Mapping[str, Any], ledger: Ledger, out: Mapping[str, Any]
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Keep where the chat's read is, the messages read and not passed on (T293), and count
        a failed read in the routine cache; the forward that tells the orchestrator once a chat
        could not be read several times in a row (T253), and the step to fetch next."""
        chat_id = str(teams_read["chat_id"])
        kept = routine_mod.load_cache(self.home)
        replay = teams_read.get("replay")
        if replay is not None:
            if "next" in replay:
                return replay.get("alert"), replay["next"]
            steps = kept.get("teams_steps")  # the record is lost: the step kept is the next one
            step = steps.get(chat_id) if isinstance(steps, dict) else None
            return None, step if isinstance(step, dict) else None
        progress = teams_read["progress"]
        now = utc_now()
        entry = routine_mod.note_fetch(
            kept,
            chat_id,
            progress["failure"],
            now,
            read_through=progress["failure"] is None and progress["next"] is None,
        )
        steps = kept.get("teams_steps")
        steps = dict(steps) if isinstance(steps, dict) else {}
        step = progress["next"]
        if step is None:
            steps.pop(chat_id, None)
        else:
            steps[chat_id] = step
        kept["teams_steps"] = steps
        if progress["failure"] is None and progress.get("checks"):
            # The script has run and its events are in the ledger: what it passed on is
            # remembered there (channel_replies), the rest is not read again (T293).
            passed_on = {
                str((e.get("data") or {}).get("message_id"))
                for e in out.get("events") or []
                if e.get("type") == "channel.reply_seen"
            }
            routine_mod.note_checked(kept, teams_read["job"], progress["checks"], passed_on)
        alert: dict[str, Any] | None = None
        if entry is not None:
            with ledger.view() as conn:
                message = routine_mod.fetch_alert_text(conn, chat_id, entry)
                target = routine_mod.orchestrator_session(conn, now)
            if target is None:
                alert = {
                    "send": False,
                    "note": "主会话不在线：attention 的 routine 中列出了读取失败",
                }
            else:
                alert = {"send": True, "session_id": target, "message": message}
        routine_mod.note_teams_command(
            kept, teams_read.get("command_id"), teams_read.get("request"), step, alert
        )
        try:
            self.home.cache_dir.mkdir(parents=True, exist_ok=True)
            atomic_write(self.home.cache_dir / "routine.json", json.dumps(kept).encode("utf-8"))
        except OSError:  # a lost count only delays the message; the next run starts over
            pass
        return alert, step

    def _issue_read(
        self, args: Mapping[str, Any], ledger: Ledger, config: EffectiveConfig
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Fetch GitHub issues for ``issue-scan`` outside the ledger commit lock (DN050 §4)."""
        repo_in = str(args.get("repo") or "")
        entry = issue_scan_mod.watched_repo(config, repo_in)
        if entry is None:
            return dict(args), None  # routine_run refuses the unknown row
        command_id = args.get("command_id")
        now = utc_now()
        with ledger.view() as conn:
            done = command_id is not None and (
                conn.execute(
                    "SELECT 1 FROM commands WHERE command_id = ?", (str(command_id),)
                ).fetchone()
                is not None
            )
            baseline_at = issue_scan_mod.baseline_for(
                conn, str(entry["host"]).lower(), str(entry["repository"])
            )
        kept = routine_mod.load_cache(self.home)
        first = routine_mod.teams_command(kept, command_id)
        req_key = routine_mod.request_key(args)
        if first is not None and first.get("request") != req_key:
            raise rejected(
                "command_id 已用于内容不同的命令",
                reason="command_conflict",
                command_id=str(command_id),
            )
        if first is not None or done:
            return {**args, "_issues": {"ok": False}}, {
                "entry": entry,
                "replay": first if first is not None else {},
            }
        reads = kept.get("issue_read")
        last_read = reads.get(entry["repo"]) if isinstance(reads, Mapping) else None
        _origin, lower_bound = issue_scan_mod.lower_bound_for(entry, baseline_at, last_read, now)
        result = issue_scan_mod.fetch_issues(entry, lower_bound, self.env)
        return {**args, "_issues": result}, {
            "entry": entry,
            "result": result,
            "now": now,
            "command_id": command_id,
            "request": req_key,
        }

    def _issue_after(self, issue_read: Mapping[str, Any], ledger: Ledger) -> dict[str, Any] | None:
        """Update ``cache/routine.json`` after ``issue-scan`` and alert on 3rd failure."""
        replay = issue_read.get("replay")
        if replay is not None:
            return replay.get("alert") if isinstance(replay, Mapping) else None
        kept = routine_mod.load_cache(self.home)
        entry = issue_read["entry"]
        result = issue_read["result"]
        now = str(issue_read["now"])
        error = None if result.get("ok") else str(result.get("error") or "gh api 失败")
        alert_entry = issue_scan_mod.note_issue_fetch(
            kept,
            entry,
            error,
            now,
            truncated_pages=bool(result.get("truncated_pages")),
        )
        alert: dict[str, Any] | None = None
        if alert_entry is not None:
            with ledger.view() as conn:
                target = routine_mod.orchestrator_session(conn, now)
            message = issue_scan_mod.fetch_alert_text(
                str(entry["repo"]), str(entry["repository"]), alert_entry
            )
            if target is None:
                alert = {
                    "send": False,
                    "note": "主会话不在线：attention 的 routine 中列出了读取失败",
                }
            else:
                alert = {"send": True, "session_id": target, "message": message}
        routine_mod.note_teams_command(
            kept, issue_read.get("command_id"), issue_read.get("request"), None, alert
        )
        try:
            self.home.cache_dir.mkdir(parents=True, exist_ok=True)
            atomic_write(self.home.cache_dir / "routine.json", json.dumps(kept).encode("utf-8"))
        except OSError:
            pass
        return alert

    def _forward(
        self, job_id: str, out: Mapping[str, Any], ledger: Ledger, config: EffectiveConfig
    ) -> dict[str, Any]:
        """What the routine session passes on to the orchestrator, word for word: a handed-off
        question names the human channels the user is told through (DN016 §3)."""
        channels = user_channels(config)
        with ledger.view() as conn:
            target = routine_mod.orchestrator_session(conn, utc_now())
            if job_id == watch_mod.CHAT_WATCH:
                # To the worker that added the watch, the orchestrator as fallback (DN020).
                return watch_mod.forward_for(conn, out.get("events") or [], target)
            if job_id == issue_scan_mod.ISSUE_SCAN:
                repo_in = str(out.get("_issue_repo") or "")
                events = out.get("events") or []
                seen = [e for e in events if e.get("type") == "routine.issue_seen"]
                if not seen:
                    message = ""
                else:
                    first_data = seen[0].get("data") or {}
                    repo_id = str(first_data.get("repo") or repo_in)
                    repository = str(first_data.get("repository") or "")
                    entry = issue_scan_mod.watched_repo(config, repo_id)
                    host = str(entry["host"]) if entry else issue_scan_mod.DEFAULT_HOST
                    message = issue_scan_mod.forward_text(
                        repo_id,
                        repository,
                        host,
                        events,
                        truncated_pages=bool(out.get("_issue_truncated")),
                    )
            elif job_id == routine_mod.SESSION_SCAN:
                message = self._session_scan(conn, config, sending=target is not None)
            else:
                message = routine_mod.forward_text(conn, job_id, out.get("events") or [], channels)
        if not message:
            return {"send": False}
        if target is None:
            return {"send": False, "note": "主会话不在线：结果已在账本中，主会话下次运行时会看到"}
        return {"send": True, "session_id": target, "message": message}

    def _note_disarm(self, out: Mapping[str, Any]) -> None:
        """A deletion the host did not confirm is not asked again while switched off this time
        (routine cache, PR #89 review r5 F4); a confirmed one leaves no mark."""
        data = out["events"][-1]["data"]
        kept = routine_mod.load_cache(self.home)
        if kept.get("generation") != data["generation"]:
            kept = {"generation": data["generation"]}
        if data.get("deleted", True):
            kept.pop(routine_mod.DISARM_TRIED, None)
        else:
            kept[routine_mod.DISARM_TRIED] = data["job_ref"]
        try:
            self.home.cache_dir.mkdir(parents=True, exist_ok=True)
            atomic_write(self.home.cache_dir / "routine.json", json.dumps(kept).encode("utf-8"))
        except OSError:  # a lost mark only asks for the deletion once more
            pass

    def _disarmed_forward(
        self, out: Mapping[str, Any], ledger: Ledger, config: EffectiveConfig
    ) -> dict[str, Any]:
        """The routine session deleted its timer: the orchestrator archives it next (CC019 §5),
        and starts the next generation when it was deleted to replace it (DN019 §7). Switched on
        again meanwhile, it is kept: no message asks to archive a session in use (PR #89 review)."""
        data = out["events"][-1]["data"]
        rotate = bool(data.get("rotate"))
        if config.get("routine.enabled") and not rotate:
            return {"send": False, "note": "例行会话已重新打开：不请主会话归档它"}
        generation = int(data["generation"])
        with ledger.view() as conn:
            target = routine_mod.orchestrator_session(conn, utc_now())
            row = conn.execute(
                "SELECT generation, session_ref FROM routine_sessions WHERE generation = ?",
                (generation,),
            ).fetchone()
        if target is None or row is None:
            return {"send": False, "note": "主会话不在线：结果已在账本中，主会话下次运行时会看到"}
        text = routine_mod.rotated_text if rotate else routine_mod.disarmed_text
        message = text(
            {"generation": row[0], "session_ref": row[1]}, deleted=bool(data.get("deleted", True))
        )
        return {"send": True, "session_id": target, "message": message}

    def _session_scan(self, conn: Any, config: EffectiveConfig, *, sending: bool) -> str:
        """The ``session-scan`` message: worker sessions to rename or archive that were not passed
        on lately (DN019 §5); when each was passed on is kept in the routine cache, and only
        when there is an orchestrator to send to."""
        kept = routine_mod.load_cache(self.home)
        fresh = routine_mod.session_scan(conn, config, kept, utc_now(), sending=sending)
        try:
            self.home.cache_dir.mkdir(parents=True, exist_ok=True)
            atomic_write(self.home.cache_dir / "routine.json", json.dumps(kept).encode("utf-8"))
        except OSError:  # a lost record only passes an item on once more
            pass
        return routine_mod.session_scan_text(fresh)

    def _routine_board(self, who: Identity, config: EffectiveConfig, ledger: Ledger) -> Any:
        cache_path = self.home.cache_dir / "routine.json"
        # A run starts every read over: fetches kept in an earlier run no longer count.
        routine_mod.clear_fetches(self.home)
        with ledger.view() as conn:
            result, kept = routine_mod.board(
                conn, config, utc_now(), routine_mod.load_cache(self.home), who.session_id
            )
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(cache_path, json.dumps(kept).encode("utf-8"))
        except OSError:  # a lost run time only makes the next run arm once more
            pass
        return result

    def _prepare_workdir(self, out: Mapping[str, Any]) -> None:
        """A research task's execution directory lives under ``work/`` and is created here: the
        one the dispatch recorded (the default ``work/<任务>/<attempt>`` when none was given)."""
        recorded = next(
            (
                e["data"].get("workdir")
                for e in out.get("events") or []
                if e.get("type") == "task.dispatch_started"
            ),
            None,
        )
        if not recorded:
            return
        workdir = workdir_path(self.home, str(recorded))
        if within(workdir, self.home.root / "work"):
            workdir.mkdir(parents=True, exist_ok=True)

    def _session_dir(self, out: Any, ledger: Ledger) -> None:
        """Before the worker's session is created, ready its execution directory (CC008 §6).

        The directory gets no permission rules of its own: a folder with its own rules asks for
        trust again even under the trusted data directory (decision 0003). A settings file that
        holds only the rules an earlier tsw wrote is removed; anything else in it is the user's.
        Only directories under ``work/`` are touched: one elsewhere (a git worktree of the
        repository) is not tsw's to write into.
        """
        events = out.get("events") if isinstance(out, dict) else None
        if not events:
            return  # a duplicate call: the first one readied the directory
        task_id, attempt_id = events[0].get("task_id"), events[0]["data"].get("attempt")
        with ledger.view() as conn:
            attempt = row_dict(
                conn.execute(
                    "SELECT workdir FROM attempts WHERE task_id = ? AND attempt = ?",
                    (task_id, attempt_id),
                ).fetchone()
            )
        recorded = (attempt or {}).get("workdir") or f"work/{task_id}/{attempt_id}"
        workdir = workdir_path(self.home, str(recorded))
        # attempt_start has created the directory (wherever it is).
        if within(workdir, self.home.root / "work") and workdir.is_dir():
            registry.configured_host(self._config()).clear_worker_settings(workdir)
        # A repository task's session is created in the worktree attempt_start made inside the
        # execution directory, so the host loads the repository's own configuration (CC006 §3).
        worktree = events[0]["data"].get("worktree") or {}
        session_dir = Path(str(worktree["path"])) if worktree.get("path") else workdir
        if session_dir.is_dir():
            # The app refuses a cwd spelled differently from the folder on disk (``A1`` for
            # ``a1``): hand back the real spelling for start_session.
            out["cwd"] = os.path.realpath(session_dir)

    def _host_tool(
        self,
        name: str,
        args: Mapping[str, Any],
        who: Identity,
        config: EffectiveConfig,
        ledger: Ledger,
    ) -> Any:
        if name == "routine_board":
            return self._routine_board(who, config.require_valid(), ledger)
        if name == "present_question":
            return _present_question(args)
        if name == "stage_file":
            host_name = str(config.get("plugins.host_integration"))
            return stage_file_mod.stage_file(
                self.home,
                who,
                registry.host(host_name),
                env=self.caller_env(),
                cwd=self.caller_cwd(),
                raw_path=str(args.get("path") or ""),
                name=_opt_str(args, "name"),
            )
        if name == "lease_acquire":
            command = lease.acquire(
                str(who.session_id),
                machine=self.machine,
                lease_minutes=lease_minutes(config),
                actor={"role": "orchestrator", "session_id": who.session_id},
            )
            return {"expires_at": ledger.commit(command).events[-1].data["expires_at"]}
        if name == "lease_release":
            ledger.commit(
                lease.release(
                    str(who.session_id),
                    machine=self.machine,
                    actor={"role": "orchestrator", "session_id": who.session_id},
                )
            )
            return {
                "released": True,
                "stood_down": True,
                "next": "另一个主会话现在可以领取（会话开始时自动，或 lease_acquire）；本会话"
                "只读运行，不再派发、验收或处理回传。用户要求本会话重新担任主会话时调用 "
                "lease_acquire。",
            }
        maintenance = Maintenance(self.home, ledger, who.session_id, self.machine)
        if name.startswith("context_"):
            service = ContextService(self.home, ledger, config.require_valid())
            if name == "context_rebuild":
                return maintenance.context_rebuild(service)
            reader = Reader(who.role, who.session_id, who.task_id, who.attempt)
            reads = {
                "context_catalog": service.catalog,
                "context_read": service.read,
                "context_search": service.search,
                "context_decisions": service.decisions,
                "context_task": service.task,
            }
            return reads[name](reader, args)
        if name == "home_backup":
            return maintenance.backup(str(args.get("dest") or ""))
        if name == "ledger_audit":
            return maintenance.audit()
        if name == "ledger_rebuild":
            config.require_valid()
            return maintenance.rebuild()
        if name == "update_record":
            return maintenance.update_record(args)
        if name == "import_orchestrator_agent":
            config.require_valid()
            return maintenance.import_orchestrator_agent(args)
        if name == "config_show":
            current = confedit.read_text(self.home)
            return {
                "valid": config.valid,
                "values": config.values,
                "sources": config.sources,
                "problems": config.problems,
                "warnings": config.warnings,
                "file_sha256": confedit.text_sha(current),
            }
        if name == "reviewer_models":
            reviewer = _opt_str(args, "reviewer")
            # One snapshot of the file: the values, their sources and the digest a later
            # config_change binds to all come from it (review T330 PR #80).
            text = confedit.read_text(self.home)
            parsed = confedit.parse(text)
            if parsed is not None:
                config = load_config(self.home, main_layer=parsed)
            offered = reviewer_models.offer(config.values, reviewer)
            target = offered["reviewer"]
            picked = offered["preselected"]
            try:
                example: Any = reviewer_models.ops(
                    config.values,
                    target,
                    str(picked["model"] or ""),
                    str(picked["effort"] or ""),
                    config.sources,
                )
            except TswError as exc:  # the old command line is the machine-local override's
                example = {"problem": exc.message}
            how = (
                "用普通回复列出编号和选项并结束本轮，短选项可先用 present_question 展示"
                if registry.configured_host(config).capabilities().message_questions
                else f"{w('app')} 中用 {w('ask_box')} 的按钮，多时列出编号"
            )
            return {
                **offered,
                "file_sha256": confedit.text_sha(text),
                "how": f"把 models 交给用户选（{how}），"
                "不替用户选；推理强度只能是所选模型的 efforts 之一。再调用 config_change："
                "ops 用 example_ops 的形式换成用户选的值，roles.reviewer 是权限类键，"
                "user_source 为用户选择时的原话，target 为 "
                '["config", file_sha256, "authorize"]（DN003 §7.2）',
                "example_ops": example,
            }
        if name == "config_history":
            change_id = _opt_str(args, "change_id")
            if change_id:
                event = confedit.find_change(ledger.storage, change_id)
                return {
                    **confedit.summary(event),
                    "before": event.data.get("before"),
                    "after": event.data.get("after"),
                    "ops": event.data.get("ops"),
                }
            return [confedit.summary(e) for e in confedit.change_events(ledger.storage)]
        if name == "inbox_ack":
            sequences = args.get("sequences")
            if not isinstance(sequences, list):
                raise rejected("sequences 应为数组", reason="invalid_input")
            result = ledger.commit(
                inbox_mod.ack(
                    sequences,
                    actor={"role": "orchestrator", "session_id": who.session_id},
                    config=config.require_valid(),
                    session_id=who.session_id,
                    machine=self.machine,
                )
            )
            return {"acked": [e.data["sequences"] for e in result.events]}
        with ledger.view() as conn:
            if name == "task_read":
                task_id = str(args.get("task_id") or who.task_id)
                if who.role == "worker" and task_id not in self._readable(conn, who):
                    raise rejected("不在授权读取集合中", reason="read_scope", task_id=task_id)
                detail = task_row(conn, task_id)
                return {
                    **detail,
                    "reviewer": selection.describe(config, detail),
                    "worker": guidance.describe_worker(
                        config, detail, current_attempt(conn, task_id)
                    ),
                    "self_review": selection.describe_self_review(config, detail),
                    "preference_candidates": candidates_mod.of_task(conn, task_id),
                    "preference_scan": candidates_mod.scan_status(
                        conn, task_id, lambda since: ledger.storage.read(since=since)
                    ),
                }
            if name == "preference_sources":
                task_id = str(args.get("task_id") or who.task_id or "")
                if not task_id:
                    raise rejected("需要 task_id", reason="invalid_input", field="task_id")
                # The user's words of other tasks are not a worker's (DN011 §2: this task only).
                if who.role == "worker" and task_id != who.task_id:
                    raise rejected(
                        "worker 只能取本任务的材料", reason="read_scope", task_id=task_id
                    )
                report = args.get("report_path")
                card = read_card(index_path(self.home), task_id).card or {}
                return candidates_mod.sources(
                    conn,
                    ledger.storage.read(since=0),
                    task_id,
                    report_path=str(report) if isinstance(report, str) and report else None,
                    projects=[str(p) for p in card.get("project_ids") or []],
                )
            if name == "task_list":
                return [
                    row_dict(r)
                    for r in conn.execute(
                        "SELECT task_id, title, repo, kind, status, revision, version "
                        "FROM tasks ORDER BY registered_seq"
                    )
                ]
            if name == "inbox":
                return inbox_mod.inbox(conn, ledger.storage, config)
            if name == "attention":
                found: dict[str, Any] = dict(
                    inbox_mod.attention(
                        conn, ledger.storage, config, routine_mod.load_cache(self.home)
                    )
                )
                notice = self._update_notice(conn, who, config)
                if notice is not None:
                    found["update"] = notice
                return found
            # Whether this session gave the lease up and should not take it back by itself.
            stood_down = lease.stood_down(conn, who.session_id)
            row = row_dict(conn.execute("SELECT * FROM leases WHERE name = 'scheduler'").fetchone())
            if row is None or row["holder_session"] is None:
                return {"lease": None, "stood_down": stood_down}
            return {
                "lease": {
                    **row,
                    "expired": lease.is_expired(row, utc_now()),
                    "mine": row["holder_session"] == who.session_id,
                },
                "stood_down": stood_down,
            }

    def _update_notice(
        self, conn: Any, who: Identity, config: EffectiveConfig
    ) -> dict[str, Any] | None:
        """The new-version check (DN030 §3.2, CC030 §3): only for the session holding the lease.
        A due check starts in the background; a version with release notes not told yet comes
        back once as the ``update`` item."""
        if not config.valid:
            return None
        row = conn.execute("SELECT holder_session FROM leases WHERE name = 'scheduler'").fetchone()
        if row is None or row[0] != who.session_id:
            return None
        commit = self.runtime.get("commit")
        update_notice.start(self.home, config, [str(commit)] if commit else [], self.env)
        return update_notice.take(
            self.home, str(config.get("control.language") or ""), str(commit) if commit else None
        )

    @staticmethod
    def _readable(conn: Any, who: Identity) -> set[str]:
        row = conn.execute(
            "SELECT read_set FROM attempts WHERE task_id = ? AND attempt = ?",
            (who.task_id, who.attempt),
        ).fetchone()
        return {str(who.task_id), *loads(row["read_set"] if row else None, [])}

    # ------------------------------------------------------------------ protocol

    def handle(self, message: Any) -> list[dict[str, Any]]:
        """What to send back for one incoming message: a response and/or notifications."""
        problem = envelope_problem(message)
        if problem is not None:
            mid = message.get("id") if isinstance(message, dict) else None
            return [_error(mid if _valid_id(mid) else None, INVALID_REQUEST, problem)]
        if "method" not in message:
            return []  # a response to something we never send
        if "id" not in message:
            return self.list_changes()  # a notification
        method, mid = message["method"], message["id"]
        params = message.get("params", {})
        try:
            if method == "initialize":
                if not isinstance(params, dict):
                    return [_error(mid, INVALID_PARAMS, "initialize 的 params 必须是对象")]
                requested = params.get("protocolVersion")
                result: Any = {
                    "protocolVersion": (
                        requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
                    ),
                    "capabilities": {"tools": {"listChanged": True}},
                    "serverInfo": {"name": "tsw", "version": __version__},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                with self._listed_lock:  # one snapshot for the list and the poll's marker
                    marker = ledger_marker(self.home)
                    who = self.listed_identity()  # on failure neither list nor marker moves
                    self.listed, self._marker = _list_key(who), marker
                result = {"tools": self.tools(who)}
            elif method == "tools/call":
                if (
                    not isinstance(params, dict)
                    or not isinstance(params.get("name"), str)
                    or not isinstance(params.get("arguments", {}), dict)
                ):
                    return [
                        _error(mid, INVALID_PARAMS, "tools/call 需要字符串 name 与对象 arguments")
                    ]
                result = self._tool_result(
                    params["name"], params.get("arguments") or {}, params.get("_meta")
                )
                if params["name"] in ("review_run", "review_status"):
                    # The idle watcher sends list changes; don't wait on its ledger lock here.
                    return [{"jsonrpc": "2.0", "id": mid, "result": result}]
            else:
                return [_error(mid, METHOD_NOT_FOUND, f"method not found: {method}")]
        except Exception as exc:  # protocol-level failure; tool errors are reported as results
            return [_error(mid, INTERNAL_ERROR, str(exc))]
        return [{"jsonrpc": "2.0", "id": mid, "result": result}, *self.list_changes()]

    def list_changes(self) -> list[dict[str, Any]]:
        """``notifications/tools/list_changed`` once the caller's role or binding has changed.

        Called after every message and, by :func:`serve`, periodically while the client is idle:
        a session is usually bound by the orchestrator while it is waiting, not while it talks.
        """
        with self._listed_lock:
            if self.listed is None:
                return []
            # Identity only changes with the ledger: compare file sizes and times first, so an
            # idle session neither reads the ledger nor takes the commit lock.
            marker = ledger_marker(self.home)
            if marker == self._marker:
                return []
            try:
                current = _list_key(self.listed_identity())
            except Exception:  # an unreadable ledger is reported by the next call, not here
                return []
            self._marker = marker
            if current == self.listed:
                return []
            self.listed = current
        return [{"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}]

    def _tool_result(self, name: str, args: Mapping[str, Any], meta: Any = None) -> dict[str, Any]:
        found = call_identity(self.env, meta)
        self._caller.env = {**self.env, SESSION_ENV: found.session_id} if found else None
        self._caller.cwd = found.cwd if found is not None else None
        try:
            with words.using_config(self._config()):
                return self._result_of(name, args)
        finally:
            self._caller.env = None
            self._caller.cwd = None

    def _result_of(self, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
        try:
            payload = self.call(name, args)
        except TswError as exc:
            if name in ("review_run", "review_status") and "lock" in exc.details:
                exc = TswError(exc.code, "评审状态暂忙，请稍后用 review_status 续查", **exc.details)
            return {
                "content": [
                    {"type": "text", "text": json.dumps(exc.to_dict(), ensure_ascii=False)}
                ],
                "isError": True,
            }
        except Exception as exc:  # an unexpected failure is reported to the model, not raised
            error = TswError(ErrorCode.UNKNOWN, "工具执行失败", error=str(exc)).to_dict()
            return {
                "content": [{"type": "text", "text": json.dumps(error, ensure_ascii=False)}],
                "isError": True,
            }
        return {
            "content": [
                {"type": "text", "text": json.dumps(payload, ensure_ascii=False, default=str)}
            ]
        }


def serve(
    home_root: Path,
    *,
    stdin: IO[str] | None = None,
    stdout: IO[str] | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    opener: Callable[[Path], Home] = open_home,
    poll_seconds: float | None = None,
) -> int:
    environ = env if env is not None else os.environ
    server = Server(opener(home_root), environ, cwd or Path.cwd())
    words.adopt_config(server._config())  # pyright: ignore[reportPrivateUsage]
    reader = stdin or sys.stdin
    writer = stdout or sys.stdout
    interval = poll_seconds or float(environ.get(POLL_ENV) or POLL_SECONDS)
    lock = threading.Lock()
    stop = threading.Event()

    def emit(items: list[dict[str, Any]]) -> None:
        if not items:
            return
        with lock:
            for item in items:
                writer.write(json.dumps(item, ensure_ascii=False) + "\n")
            writer.flush()

    def watch() -> None:
        while not stop.wait(interval):
            emit(server.list_changes())

    threading.Thread(target=watch, name="tsw-mcp-watch", daemon=True).start()
    try:
        for raw in reader:
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                emit([_error(None, -32700, "parse error")])
            else:
                emit(server.handle(message))
    finally:
        stop.set()
    return 0


def ledger_marker(home: Home) -> tuple[tuple[str, int, int], ...]:
    """Names, sizes and modification times of the ledger segments: changes with every commit."""
    found: list[tuple[str, int, int]] = []
    try:
        with os.scandir(home.ledger_dir) as entries:
            for entry in entries:
                if entry.is_file():
                    stat = entry.stat()
                    found.append((entry.name, stat.st_size, stat.st_mtime_ns))
    except OSError:
        return ()
    return tuple(sorted(found))


def _opt_str(args: Mapping[str, Any], key: str) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise rejected(f"{key} 应为字符串", reason="invalid_input", field=key)
    return value or None


def _repos_arg(args: Mapping[str, Any]) -> dict[str, Any] | None:
    """``review_run``'s ranges of extra repositories (DN039 §2): an object of objects."""
    value = args.get("repos")
    if value is None:
        return None
    if not isinstance(value, dict) or not all(
        isinstance(v, dict) for v in cast("dict[str, Any]", value).values()
    ):
        raise rejected(
            "repos 应为 {仓库 id: {head, base}} 对象", reason="invalid_input", field="repos"
        )
    return dict(cast("dict[str, Any]", value))


def _valid_id(value: Any) -> bool:
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def envelope_problem(message: Any) -> str | None:
    """Why a message is not a valid JSON-RPC 2.0 request, notification or response."""
    if not isinstance(message, dict):
        return "消息必须是 JSON 对象（不支持批量请求）"
    if message.get("jsonrpc") != "2.0":
        return 'jsonrpc 必须是 "2.0"'
    if "method" in message:
        if not isinstance(message["method"], str):
            return "method 必须是字符串"
        if "id" in message and not _valid_id(message["id"]):
            return "id 必须是字符串或整数"
        if "params" in message and not isinstance(message["params"], (dict, list)):
            return "params 必须是对象或数组"
        return None
    if _valid_id(message.get("id")) and ("result" in message or "error" in message):
        return None
    return "缺少 method"


def _error(mid: Any, code: int, text: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}


def _list_key(who: Identity) -> ListKey:
    """What the listed tools depend on: the role, whether it is a pending worker, the attempt."""
    return (who.role, who.pending, who.task_id, who.attempt)


def tool_names() -> list[str]:
    return sorted(HOST_TOOLS)


# Inputs only a host that needs them is offered (DN049 §3.2, §3.3): the binding mark a session
# names in whoami, and the worktree a receipt hands back. The tools accept them whatever the
# host; hosts that start sessions where tsw says do not list them, so their lists stay as they
# were.
BINDING_FIELD = {
    "binding": {
        "type": "string",
        "description": "提示语给出的绑定标记：会话的第一个动作带它调用 whoami（DN049 §3.3）",
    }
}
WORKTREE_FIELD = {
    "worktree": {
        "type": "object",
        "description": "宿主为会话新建的 worktree：path 与 branch（从宿主读回，DN049 §3.2）",
        "properties": {"path": {"type": "string"}, "branch": {"type": "string"}},
        "required": ["path"],
    }
}


def _with_host_fields(
    listed: list[dict[str, Any]], config: EffectiveConfig
) -> list[dict[str, Any]]:
    from tsw.plugins.catalog import SESSIONS  # noqa: PLC0415

    def caps(role: str) -> Any:
        try:
            return SESSIONS.get(str(config.get(f"roles.{role}.session")))
        except Exception:  # an unreadable configuration lists what every host has
            return None

    worker = caps("worker")
    routine = caps("routine")
    marks = any(c is not None and not c.open_existing_dir for c in (worker, routine))
    made = worker is not None and worker.host_worktree
    out: list[dict[str, Any]] = []
    for listed_tool in listed:
        extra: dict[str, Any] = {}
        if listed_tool["name"] == "whoami" and marks:
            extra = BINDING_FIELD
        elif listed_tool["name"] == "attempt_reconcile" and made:
            extra = WORKTREE_FIELD
        if not extra:
            out.append(listed_tool)
            continue
        schema = dict(listed_tool["inputSchema"])
        schema["properties"] = {**dict(schema.get("properties") or {}), **extra}
        out.append({**listed_tool, "inputSchema": schema})
    return out
