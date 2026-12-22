# Configuration is untyped JSON walked generically; unknown-type reports carry no signal here.
# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false
# pyright: reportUnknownArgumentType=false
"""The unified configuration (DN003).

The effective configuration merges three layers in order: built-in defaults, the data directory's
``config/task-steward.json`` and the machine-local ``config/task-steward.local.json``. Objects merge
field by field, arrays are replaced, and ``null`` removes a field. Validation (DN003 §4) runs on
the merged result; any problem refuses every write command while read commands keep working.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from tsw.errors import rejected
from tsw.home import Home
from tsw.plugins.catalog import CHANNELS, HOST_INTEGRATIONS, SESSIONS, STORAGE_BACKENDS

CONFIG_FILE = "config/task-steward.json"
LOCAL_FILE = "config/task-steward.local.json"
VERSION = 1
EFFORTS = ("low", "medium", "high", "xhigh", "max")
PERMISSION_ORDER = ("ask", "edits", "auto", "full")
SEVERITIES = ("critical", "high", "medium", "low", "info")
SELF_REVIEW = ("required", "off")  # review.self_review (DN004 §9)
# The model aliases the ``claude`` command line accepts (CC004 §4): each stands for the host's
# current model of that family.
CLAUDE_ALIASES = ("sonnet", "opus", "haiku", "fable")
# Session adapters an earlier version had and this one removed, with what to use instead.
REMOVED_SESSIONS = {"claude-subagent": "claude-headless"}
MODEL_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
REPOSITORY_SLUG = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
# Fields a machine-local override may set (DN003 §5); ``*`` matches one map key.
LOCAL_WHITELIST = (
    "repositories.*.path",
    "worktrees.root",
    "roles.reviewer.executable",
    "accounts.*.auth.config_dir",
    "import.sources.*.root",
)
# Old names for turning review off: refused. Only the user turns self-review off, with
# ``review.self_review`` (DN003 §3.1, DN004 §9).
FORBIDDEN = ("review.required", "review.require_final_head_reviewed", "review.on_unavailable")
REMOVED_WITH_WARNING = ("roles.comparison",)
# The hooks' guardrails (CC008 §3, CP008 §3) as ``guardrails.disabled`` sees them (DN003 §3.5c,
# DN008 §5 rule 4): the user may switch off the two that guard tsw's own files; the others guard
# the state machine or where the user's words come from and stay on. Retired numbers are never
# reused (decisions 0008 and 0009).
GUARDRAILS_DISABLEABLE = ("CC-B1", "CC-B2")
GUARDRAILS_ALWAYS_ON = ("CC-B8", "CC-B9", "CC-B10", "CC-B11", "CC-B13", "CC-B15")
GUARDRAILS_RETIRED = ("CC-B3", "CC-B4", "CC-B5", "CC-B6", "CC-B7", "CC-B12", "CC-B14")
# Default fields that a configuration may delete with ``null`` (DN003 §5a); every other default
# field must be present in the effective configuration.
OPTIONAL = ("roles.reviewer.fallback_session", "input.decision_digest.channel")
# Map containers whose entries are user data, not required fields.
MAPS = ("repositories", "accounts", "notifications", "import.sources", "model_guidance.series")

DEFAULTS: dict[str, Any] = {
    "version": VERSION,
    "control": {
        "language": "zh-CN",
        "ledger_dir": "ledger",
        "runs_dir": "runs",
        "todo_index": "todo/TODO.md",
        "status_page": "views/STATUS.html",
        "archive_page": "views/ARCHIVE.html",
        "data_dir_sync": {"enabled": False},
    },
    "plugins": {
        "host_integration": "claude-code",
        "sessions": [
            "claude-app",
            "claude-headless",
            "codex-app-server",
            "codex-exec",
            "copilot-cli",
        ],
        "human_channels": ["in-session"],
        "storage": {"use": "fs"},
    },
    "input": {
        "triage": "orchestrator_judgment",
        # A worker asks the user in its own session first; with no reply for this long the
        # question is handed to the orchestrator (DN016 §6).
        "in_session_timeout_minutes": 10,
        "decision_digest": {
            "enabled": True,
            "schedule": "daily_and_on_task_done",
            "channel": "local",
        },
        # Where Teams question cards go: "self" is the user's own chat (DN014 §3).
        "teams": {"chat": "self"},
    },
    "roles": {
        "orchestrator": {
            "session": "claude-app",
            "model": "claude-opus-5-5",
            "effort": "medium",
            "permission_mode": "auto",
        },
        "worker": {
            "session": "claude-app",
            "model": "claude-opus-5-5",
            "effort": "high",
            "permission_mode": "auto",
            "context": "fresh",
            "allow_in_task_subagents": True,
        },
        "reviewer": {
            "session": "codex-app-server",
            "fallback_session": "codex-exec",
            "model": "gpt-6-astra",
            "effort": "medium",
            "timeout_seconds": 1800,
        },
        # The routine session runs the routine board (DN019); it only runs scripts.
        "routine": {
            "session": "claude-app",
            "model": "claude-sonnet-5-5",
            "effort": "low",
            "permission_mode": "auto",
        },
    },
    "routine": {
        "enabled": True,
        "interval_minutes": 10,
        "renew_after_days": 6,
        "context_reset_hours": 24,
        "stale_after_intervals": 3,
        # Characters of a Teams message body passed on (DN019 §6, T286).
        "teams_message_chars": 400,
        "teams_lookback_hours": 24,  # deprecated: no longer read (DN019 §6)
    },
    "review": {
        "max_rounds": 3,
        "orchestrator_extension_limit": 3,
        "retry_limit": 2,
        "block_on": ["critical", "high"],
        "incremental": "resume_thread",
        # ``off``: no self-review (DN004 §9); ``repositories.<id>.self_review`` overrides it.
        "self_review": "required",
    },
    "ledger": {"segment_max_mb": 16, "checkpoint_every": 64},
    "context": {
        "catalog_page_size": 8,
        "max_chars": 20000,
        "fts_tokenizer": "trigram",
        "short_query_fallback": "like_cards_only",
        "require_read_reason": True,
    },
    "scheduling": {
        "max_workers": 5,
        "lease_minutes": 120,
        "prestart": {"enabled": True, "max_standby": 10},
        # The spare-session pool (DN038, T363): sessions bound to no task, made in the
        # user's turns and claimed where no session can be created.
        "spare": {"enabled": True, "count": 2, "max_age_hours": 24},
        "wake": {
            "worker_message_parent": True,
            "reportable_events": [
                "worker.submitted",
                "worker.question",
                "input.handed_off",
                "channel.reply_seen",
                "task.paused",
                "report_back",
                "task.requirement_changed",
            ],
        },
    },
    "sessions": {
        "name_pattern": "{task_id_lower}-{attempt}-g{generation}",
        "archive_on_accept": False,
        "archive_on_archive": True,
        # Prefixes of a worker session's title while it is on standby and once its task is
        # accepted / cancelled (DN037); an empty string adds none.
        "title_on_standby": "[待命]",
        # A spare session's title is "<prefix> S<n>" (DN038).
        "title_on_spare": "[备用]",
        "title_on_accept": "[已验收]",
        "title_on_cancel": "[已取消]",
    },
    "worktrees": {
        "root": "~/tsw-worktrees",
        "branch_pattern": "tsw/{task_id_lower}-{attempt}",
        "work_dir": "work/{task_id}/{attempt}",
    },
    "reports": {"formats": ["md", "html"], "html_from_md": True, "print_styles": True},
    # How a self-update's impactful steps are applied, and the hosted Dashboard's port
    # (DN003 §3.6, DN030 §1 and DN022 §1; T283).
    # ``auto_on_app_close``: the hosted Dashboard updates tsw when the host app closes (DN033,
    # T398). ``check``: how often the main session looks for a new version (DN030 §3.2, T400).
    "update": {
        "reload": "restart_host",
        "instructions": "compact",
        "auto_on_app_close": True,
        "check": "daily",
    },
    "dashboard": {"port": 47800},
    "repositories": {},
    "accounts": {},
    "notifications": {},
    # The guardrails the user switched off (DN003 §3.5c): only CC-B1 and CC-B2 may be listed.
    "guardrails": {"disabled": []},
    # Model-series conditional guidance (DN051): disabled by default so existing configs keep
    # their previous behavior on upgrade; new installs or explicit config_change enable it.
    "model_guidance": {"enabled": False, "series": {}},
    "policies": {
        # Kept for configuration files that set it; no hook reads it since decision 0008.
        "executable_hashing": "forbidden_without_user_approval",
        "email": "draft_only",
        "pr_default_state": "ready_for_review",
        "user_acceptance_source_required": True,
        "auto_archive_days": 7,
        "reserved_for_user": [
            "send_email",
            "merge_protected_branch",
            "production_deploy",
            "delete_user_data",
        ],
    },
    "import": {"sources": {}},
}

# ---------------------------------------------------------------------- schema

S: dict[str, Any] = {"type": "str"}
B: dict[str, Any] = {"type": "bool"}
STRS: dict[str, Any] = {"type": "list", "item": S}


def _int(minimum: int = 0, maximum: int | None = None) -> dict[str, Any]:
    spec: dict[str, Any] = {"type": "int", "min": minimum}
    if maximum is not None:
        spec["max"] = maximum
    return spec


def _obj(**fields: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "fields": fields}


def _choice(*values: str) -> dict[str, Any]:
    return {"type": "str", "choices": values}


ROLE_COMMON = {"session": S, "model": S, "effort": _choice(*EFFORTS)}
SCHEMA: dict[str, Any] = _obj(
    version=_int(1),
    control=_obj(
        language=S,
        ledger_dir=S,
        runs_dir=S,
        todo_index=S,
        status_page=S,
        archive_page=S,
        data_dir_sync=_obj(enabled=B),
        # The data directory's project in the host, for hosts that start sessions in projects
        # (DN003 §3.5b, T423): the successor main session's exception is given only there.
        host_project=S,
    ),
    plugins=_obj(
        host_integration=S,
        sessions=STRS,
        human_channels=STRS,
        storage=_obj(use=S),
    ),
    input=_obj(
        triage=_choice("orchestrator_judgment", "human_direct"),
        channels=STRS,
        in_session_timeout_minutes=_int(1),
        decision_digest=_obj(enabled=B, schedule=S, channel=S),
        # No effect since the routine board collects Teams replies (DN003 §3.1a); still accepted.
        teams_poll=_obj(interval_minutes=_int(1), max_interval_minutes=_int(1)),
        teams=_obj(chat=S),
    ),
    roles=_obj(
        orchestrator=_obj(**ROLE_COMMON, permission_mode=_choice(*PERMISSION_ORDER)),
        worker=_obj(
            **ROLE_COMMON,
            permission_mode=_choice(*PERMISSION_ORDER),
            context=_choice("fresh"),
            prompt_template=S,
            allow_in_task_subagents=B,
        ),
        reviewer=_obj(
            **ROLE_COMMON,
            fallback_session=S,
            context_window=_int(1),
            timeout_seconds=_int(1),
            executable=S,
        ),
        routine=_obj(**ROLE_COMMON, permission_mode=_choice(*PERMISSION_ORDER)),
    ),
    routine=_obj(
        enabled=B,
        interval_minutes=_int(1),
        renew_after_days=_int(1),
        context_reset_hours=_int(1),
        stale_after_intervals=_int(1),
        teams_message_chars=_int(100, 4000),
        teams_lookback_hours=_int(1),  # deprecated (T243 a2): no longer read (DN003 §3.1b)
    ),
    review=_obj(
        max_rounds=_int(1),
        orchestrator_extension_limit=_int(0),
        retry_limit=_int(0),
        block_on={"type": "list", "item": _choice(*SEVERITIES)},
        incremental=_choice("resume_thread", "fresh"),
        self_review=_choice(*SELF_REVIEW),
        prompt_templates=_obj(code=S, design=S, research=S),
        output_schema=S,
    ),
    ledger=_obj(segment_max_mb=_int(1), checkpoint_every=_int(1)),
    context=_obj(
        catalog_page_size=_int(1),
        max_chars=_int(1),
        fts_tokenizer=S,
        short_query_fallback=S,
        require_read_reason=B,
    ),
    scheduling=_obj(
        max_workers=_int(1),
        lease_minutes=_int(1),
        prestart=_obj(enabled=B, max_standby=_int(0)),
        spare=_obj(enabled=B, count=_int(0), max_age_hours=_int(1)),
        wake=_obj(worker_message_parent=B, reportable_events=STRS),
    ),
    sessions=_obj(
        name_pattern=S,
        archive_on_accept=B,
        archive_on_archive=B,
        title_on_standby=S,
        title_on_spare=S,
        title_on_accept=S,
        title_on_cancel=S,
    ),
    worktrees=_obj(root=S, branch_pattern=S, work_dir=S),
    reports=_obj(formats=STRS, html_from_md=B, print_styles=B),
    update=_obj(
        reload=_choice("restart_host", "new_session", "reload_mcp"),
        instructions=_choice("compact", "clear", "reload"),
        auto_on_app_close=B,
        check=_choice("daily", "weekly", "off"),
    ),
    dashboard=_obj(port=_int(1024, 65535)),
    repositories={
        "type": "map",
        "item": _obj(
            aliases=STRS,
            path=S,
            provider=S,
            host=S,
            repository=S,
            remote=S,
            base_ref=S,
            # The repository's project in the host, for hosts that start sessions only in
            # their own projects (DN049 §3.7, CP010 §1).
            host_project=S,
            integration_branch=S,
            auth_profile=S,
            commit_identity=_obj(name=S, email=S),
            instructions=STRS,
            worktree_files={"type": "list", "item": _obj(source=S, destination=S)},
            validation={"type": "list", "item": {"type": "any"}},
            delivery=_obj(push=B, create_pr=B, merge=B),
            self_review=_choice(*SELF_REVIEW),
            scheduling=_obj(max_code_tasks=_int(1)),
            issues=_obj(watch=B, every_minutes=_int(1, 1440), since=S, authors=STRS),
        ),
    },
    accounts={
        "type": "map",
        "item": _obj(provider=S, host=S, account=S, auth=_obj(kind=S, config_dir=S)),
    },
    notifications={"type": "map", "item": {"type": "any"}},
    guardrails=_obj(disabled=STRS),
    policies=_obj(
        executable_hashing=S,
        email=S,
        pr_default_state=S,
        user_acceptance_source_required=B,
        auto_archive_days=_int(1),
        reserved_for_user=STRS,
    ),
    **{"import": _obj(sources={"type": "map", "item": _obj(root=S, mode=S, resumable=STRS)})},
    model_guidance=_obj(
        enabled=B,
        series={
            "type": "map",
            "item": _obj(
                match_prefixes=STRS,
                kinds={"type": "list", "item": _choice("research", "design", "code")},
                author_brief=S,
                review_of_author=S,
                as_reviewer=S,
            ),
        },
    ),
)


def _check(value: Any, spec: dict[str, Any], path: str, problems: list[str]) -> None:
    kind = spec["type"]
    if kind == "any":
        return
    if kind == "object":
        if not isinstance(value, dict):
            problems.append(f"{path}: 应为对象")
            return
        fields: dict[str, Any] = spec["fields"]
        for key, item in value.items():
            child = f"{path}.{key}" if path else str(key)
            if key not in fields:
                problems.append(f"{child}: 未知字段")
                continue
            _check(item, fields[key], child, problems)
        return
    if kind == "map":
        if not isinstance(value, dict):
            problems.append(f"{path}: 应为对象")
            return
        for key, item in value.items():
            _check(item, spec["item"], f"{path}.{key}", problems)
        return
    if kind == "list":
        if not isinstance(value, list):
            problems.append(f"{path}: 应为数组")
            return
        for index, item in enumerate(value):
            _check(item, spec["item"], f"{path}[{index}]", problems)
        return
    if kind == "str":
        if not isinstance(value, str):
            problems.append(f"{path}: 应为字符串")
        elif "choices" in spec and value not in spec["choices"]:
            problems.append(f"{path}: 取值应为 {list(spec['choices'])} 之一")
        return
    if kind == "bool":
        if not isinstance(value, bool):
            problems.append(f"{path}: 应为布尔值")
        return
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            problems.append(f"{path}: 应为整数")
        elif value < spec["min"]:
            problems.append(f"{path}: 不能小于 {spec['min']}")
        elif "max" in spec and value > spec["max"]:
            problems.append(f"{path}: 不能大于 {spec['max']}")


# ---------------------------------------------------------------------- merge


def merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Objects merge by field, arrays and scalars are replaced, ``None`` deletes the field."""
    out = copy.deepcopy(base)
    for key, value in overlay.items():
        if value is None:
            out.pop(key, None)
        elif isinstance(value, dict):
            current = out.get(key)
            out[key] = merge(current if isinstance(current, dict) else {}, value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _leaves(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict) and value:
        out: dict[str, Any] = {}
        for key, item in value.items():
            out.update(_leaves(item, f"{prefix}.{key}" if prefix else str(key)))
        return out
    return {prefix: value}


def _segment_allowed(path: tuple[str, ...]) -> bool:
    return any(
        len(path) == len(wanted) and all(w in ("*", p) for p, w in zip(path, wanted, strict=True))
        for wanted in (tuple(pattern.split(".")) for pattern in LOCAL_WHITELIST)
    )


def _is_prefix_of_allowed(path: tuple[str, ...]) -> bool:
    return any(
        len(path) < len(wanted)
        and all(w in ("*", p) for p, w in zip(path, wanted[: len(path)], strict=True))
        for wanted in (tuple(pattern.split(".")) for pattern in LOCAL_WHITELIST)
    )


def _leaf_paths(value: Any, prefix: tuple[str, ...]) -> list[tuple[str, ...]]:
    if isinstance(value, dict) and value:
        out: list[tuple[str, ...]] = []
        for key, item in cast("dict[Any, Any]", value).items():
            out.extend(_leaf_paths(item, (*prefix, str(key))))
        return out
    return [prefix]


def _filter_local(layer: dict[str, Any], problems: list[str]) -> dict[str, Any]:
    """Validate and filter a machine-local layer by actual key segments (a map key such as a
    repository ID may contain dots). Whitelisted keys keep their raw values (including empty
    objects or wrong types) so schema validation catches them; any disallowed key is recorded
    in ``problems`` and dropped so it can never take effect (DN003 §4, §5)."""

    def walk(node: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any]:
        kept: dict[str, Any] = {}
        for key, item in node.items():
            seg = str(key)
            child = (*path, seg)
            if _segment_allowed(child):
                kept[seg] = item
            elif isinstance(item, dict) and item and _is_prefix_of_allowed(child):
                sub = walk(cast("dict[str, Any]", item), child)
                if sub:
                    kept[seg] = sub
            else:
                allowed = list(LOCAL_WHITELIST)
                for leaf in _leaf_paths(item, child):
                    problems.append(
                        f"{LOCAL_FILE}: 不允许覆盖 {'.'.join(leaf)}（只允许 {allowed}）"
                    )
        return kept

    return walk(layer, ())


def get(values: dict[str, Any], dotted: str, default: Any = None) -> Any:
    current: Any = values
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            return default
        current = current[part]
    return current


# How a few common language tags (``control.language``, DN003 §3.5a) read in generated text; any
# other tag is shown as configured.
LANGUAGE_NAMES = {
    "zh": "中文",
    "zh-cn": "简体中文",
    "zh-hans": "简体中文",
    "zh-tw": "繁體中文",
    "zh-hant": "繁體中文",
    "en": "English",
    "en-us": "English",
    "en-gb": "English",
    "ja": "日本語",
    "ja-jp": "日本語",
}


def language_shown(tag: str) -> str:
    """``简体中文（`zh-CN`）`` for a known tag, the tag in backticks otherwise."""
    name = LANGUAGE_NAMES.get(tag.lower())
    return f"{name}（`{tag}`）" if name else f"`{tag}`"


def normalize_model_id(model: str) -> str:
    """Drop a context suffix such as ``[1m]`` that hosts append to receipts (DN003 §1)."""
    return re.sub(r"\[[^\]]*\]$", "", model.strip())


def same_model(a: str, b: str) -> bool:
    """Whether two model names may be the same model: equal IDs, or a ``claude`` alias such as
    ``opus`` and an ID of that family such as ``claude-opus-5-5``."""
    a, b = normalize_model_id(a), normalize_model_id(b)
    if a == b:
        return True
    for alias, full in ((a, b), (b, a)):
        if alias in CLAUDE_ALIASES and full.startswith(f"claude-{alias}"):
            return True
    return False


# ---------------------------------------------------------------------- load


@dataclass
class EffectiveConfig:
    values: dict[str, Any]
    sources: dict[str, str]
    problems: list[str] = field(default_factory=lambda: [])
    warnings: list[str] = field(default_factory=lambda: [])

    @property
    def valid(self) -> bool:
        return not self.problems

    def get(self, dotted: str, default: Any = None) -> Any:
        return get(self.values, dotted, default)

    def require_valid(self) -> EffectiveConfig:
        if self.problems:
            raise rejected(
                "配置无效，拒绝写命令（运行 tsw config validate 查看）",
                reason="config_invalid",
                problems=self.problems,
            )
        return self


def _read_layer(path: Path, problems: list[str]) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        problems.append(f"{path.name}: 不是合法的 JSON（{exc.msg}，第 {exc.lineno} 行）")
        return {}
    if not isinstance(raw, dict):
        problems.append(f"{path.name}: 顶层应为对象")
        return {}
    return raw


def load_config(home: Home, *, main_layer: dict[str, Any] | None = None) -> EffectiveConfig:
    """The effective configuration; ``main_layer`` replaces the data directory's file (used to
    validate a proposed change before it is written)."""
    problems: list[str] = []
    warnings: list[str] = []
    main = (
        copy.deepcopy(main_layer)
        if main_layer is not None
        else _read_layer(home.path(CONFIG_FILE), problems)
    )
    local = _read_layer(home.path(LOCAL_FILE), problems)

    for dotted in REMOVED_WITH_WARNING:
        parent, _, leaf = dotted.rpartition(".")
        container = get(main, parent)
        if isinstance(container, dict) and leaf in container:
            container.pop(leaf)
            warnings.append(f"{dotted}: 已删除的字段，已忽略")

    # Validated and filtered by actual key segments: disallowed keys are recorded in problems
    # and never merged; whitelisted keys keep their raw values for schema validation (DN003 §5).
    local = _filter_local(local, problems)

    values = merge(merge(DEFAULTS, main), local)
    sources = dict.fromkeys(_leaves(values), "default")
    for layer, name in ((main, "config"), (local, "local")):
        for dotted, value in _leaves(layer).items():
            if value is not None and dotted in sources:
                sources[dotted] = name
    effective = EffectiveConfig(
        values=values, sources=sources, problems=problems, warnings=warnings
    )
    _validate(effective, home)
    return effective


# ---------------------------------------------------------------------- validation (DN003 §4)


def _validate(config: EffectiveConfig, home: Home) -> None:
    values, problems = config.values, config.problems
    for dotted in FORBIDDEN:
        if get(values, dotted) is not None:
            problems.append(f"{dotted}: 不能配置；不做自评审用 review.self_review（DN004 §9）")
            parent, _, leaf = dotted.rpartition(".")
            container = get(values, parent)
            if isinstance(container, dict):
                container.pop(leaf, None)
    if values.get("version") != VERSION:
        problems.append(f"version: 必须为 {VERSION}")
    structural: list[str] = []
    _check(values, SCHEMA, "", structural)
    for dotted in _leaves(DEFAULTS):
        if dotted in OPTIONAL or any(dotted.startswith(m + ".") for m in MAPS):
            continue
        if get(values, dotted) is None:
            structural.append(f"{dotted}: 缺少必填字段")
    problems.extend(structural)
    if structural:
        # Semantic rules assume the structure is right; report the structure first.
        return

    # Rule 2: model ids and efforts.
    for role in ("orchestrator", "worker", "reviewer", "routine"):
        model = get(values, f"roles.{role}.model")
        if isinstance(model, str) and not MODEL_ID.match(model):
            problems.append(f"roles.{role}.model: 模型 ID 格式不正确")

    # Rule 3: a worker never runs with more permission than the orchestrator.
    orch_mode = get(values, "roles.orchestrator.permission_mode")
    worker_mode = get(values, "roles.worker.permission_mode")
    if (
        orch_mode in PERMISSION_ORDER
        and worker_mode in PERMISSION_ORDER
        and PERMISSION_ORDER.index(worker_mode) > PERMISSION_ORDER.index(orch_mode)
    ):
        problems.append("roles.worker.permission_mode: 不能高于 roles.orchestrator.permission_mode")
    routine_mode = get(values, "roles.routine.permission_mode")
    if (
        orch_mode in PERMISSION_ORDER
        and routine_mode in PERMISSION_ORDER
        and PERMISSION_ORDER.index(routine_mode) > PERMISSION_ORDER.index(orch_mode)
    ):
        if config.sources.get("roles.routine.permission_mode") == "default":
            # A configuration written before the routine session existed must stay valid: the
            # default follows the orchestrator's mode down (DN003 §3.1).
            values["roles"]["routine"]["permission_mode"] = orch_mode
            config.sources["roles.routine.permission_mode"] = "derived"
        else:
            problems.append(
                "roles.routine.permission_mode: 不能高于 roles.orchestrator.permission_mode"
            )
    interval = get(values, "routine.interval_minutes")
    if (
        isinstance(interval, int)
        and not isinstance(interval, bool)
        and interval > 0
        and not (60 % interval == 0 or (interval % 60 == 0 and 1440 % interval == 0))
    ):
        problems.append("routine.interval_minutes: 须能整除 60，或为 60 的整数倍且能整除 1440")

    _validate_plugins(values, problems, config.warnings)
    _validate_host(values, problems, config.sources)
    _validate_input(values, problems, config.sources)
    _validate_paths(values, problems, home)
    _validate_repositories(values, problems, home)
    _validate_guardrails(values, problems)
    _validate_model_guidance(values, problems, home)


def _validate_model_guidance(values: dict[str, Any], problems: list[str], home: Home) -> None:
    """Check ``model_guidance.series`` prefixes and builtin/file templates (DN051 §4)."""
    series = get(values, "model_guidance.series")
    if not isinstance(series, dict):
        return
    from tsw.guidance import BUILTIN_PREFIX, BUILTINS, GUIDANCE_SLOTS  # noqa: PLC0415

    for name, entry in series.items():
        if not isinstance(entry, dict):
            continue
        prefixes = entry.get("match_prefixes")
        if not isinstance(prefixes, list) or not prefixes:
            problems.append(f"model_guidance.series.{name}.match_prefixes: 至少需要一个非空前缀")
        else:
            for idx, prefix in enumerate(prefixes):
                if not isinstance(prefix, str) or not prefix.strip():
                    problems.append(
                        f"model_guidance.series.{name}.match_prefixes[{idx}]: 前缀不能为空"
                    )
        kinds = entry.get("kinds")
        if not isinstance(kinds, list) or not kinds:
            problems.append(f"model_guidance.series.{name}.kinds: 至少需要一个任务类型")
        for slot in GUIDANCE_SLOTS:
            spec = entry.get(slot)
            if not isinstance(spec, str):
                continue
            cleaned = spec.strip()
            if not cleaned:
                problems.append(f"model_guidance.series.{name}.{slot}: 模板标识不能为空")
            elif cleaned.startswith(BUILTIN_PREFIX):
                key = cleaned[len(BUILTIN_PREFIX) :]
                if key not in BUILTINS:
                    problems.append(
                        f"model_guidance.series.{name}.{slot}: 未知的内置模板 {cleaned}"
                    )
            elif not resolve_path(home, cleaned).is_file():
                problems.append(f"model_guidance.series.{name}.{slot}: 文件不存在 {cleaned}")


def _validate_guardrails(values: dict[str, Any], problems: list[str]) -> None:
    """``guardrails.disabled`` lists only guardrails the user may switch off (DN003 §3.5c)."""
    listed = get(values, "guardrails.disabled")
    if not isinstance(listed, list):
        return
    allowed = "、".join(GUARDRAILS_DISABLEABLE)
    for rule in cast("list[Any]", listed):
        if rule in GUARDRAILS_DISABLEABLE:
            continue
        if rule in GUARDRAILS_ALWAYS_ON:
            problems.append(
                f"guardrails.disabled: {rule} 不可关闭（它护着状态机或用户来源，DN008 §5）；"
                f"只能关闭 {allowed}"
            )
        elif rule in GUARDRAILS_RETIRED:
            problems.append(f"guardrails.disabled: {rule} 已退役，不需要关闭；只能关闭 {allowed}")
        else:
            problems.append(f"guardrails.disabled: 未知的护栏规则 {rule!r}；只能关闭 {allowed}")


def _validate_plugins(values: dict[str, Any], problems: list[str], warnings: list[str]) -> None:
    host = get(values, "plugins.host_integration")
    if isinstance(host, str) and host not in HOST_INTEGRATIONS:
        problems.append(f"plugins.host_integration: 本版本不提供 {host}")
    storage = get(values, "plugins.storage.use")
    if isinstance(storage, str) and storage not in STORAGE_BACKENDS:
        problems.append(f"plugins.storage.use: 本版本不提供 {storage}")
    loaded = [s for s in get(values, "plugins.sessions", []) if isinstance(s, str)]
    for name in loaded:
        if name in REMOVED_SESSIONS:
            problems.append(_removed(f"plugins.sessions 中的 {name}", name))
        elif name not in SESSIONS:
            problems.append(f"plugins.sessions: 本版本不提供会话适配器 {name}")
    for name in get(values, "plugins.human_channels", []) or []:
        if isinstance(name, str) and name not in CHANNELS:
            problems.append(f"plugins.human_channels: 本版本不提供人类渠道 {name}")

    def session(role_path: str) -> str | None:
        name = get(values, role_path)
        if name is None:
            return None
        if isinstance(name, str) and name in REMOVED_SESSIONS:
            problems.append(_removed(role_path, name))
            return None
        if not isinstance(name, str) or name not in loaded or name not in SESSIONS:
            problems.append(f"{role_path}: 必须是 plugins.sessions 中已加载的会话适配器")
            return None
        return name

    orchestrator = session("roles.orchestrator.session")
    worker = session("roles.worker.session")
    if worker is not None:
        _validate_worker_caps(values, problems, worker)
        caps = SESSIONS[worker]
        if not caps.interactive:
            problems.append(f"roles.worker.session: {worker} 不能承载 worker（缺少 interactive）")
        if (
            caps.execution == "delegated"
            and orchestrator is not None
            and SESSIONS[orchestrator].host != caps.host
        ):
            problems.append(f"roles.worker.session: delegated 的 {worker} 必须与主会话在同一宿主")
    routine = session("roles.routine.session") if get(values, "routine.enabled") else None
    if routine is not None:
        caps = SESSIONS[routine]
        if not caps.interactive or not caps.timer:
            problems.append(
                f"roles.routine.session: {routine} 不能承载例行会话（须 interactive 且有 timer）"
            )
        renew = get(values, "routine.renew_after_days")
        interval = get(values, "routine.interval_minutes")
        if (
            caps.timer_days is not None
            and isinstance(renew, int)
            and isinstance(interval, int)
            and renew * 1440 + interval >= caps.timer_days * 1440
        ):
            # The renewal happens at the first run after renew_after_days: it must come before
            # the host drops the timer.
            problems.append(
                f"routine.renew_after_days: 须在 {routine} 的定时任务到期（{caps.timer_days} 天）"
                "前续期（续期天数加一个运行间隔要小于该期限）"
            )
        if (
            caps.execution == "delegated"
            and orchestrator is not None
            and SESSIONS[orchestrator].host != caps.host
        ):
            problems.append(f"roles.routine.session: delegated 的 {routine} 必须与主会话在同一宿主")
    reviewer_model = get(values, "roles.reviewer.model")
    for role_path in ("roles.reviewer.session", "roles.reviewer.fallback_session"):
        reviewer = session(role_path)
        if reviewer is None:
            continue
        problem = reviewer_problem(
            reviewer,
            reviewer_model
            if role_path == "roles.reviewer.session" and isinstance(reviewer_model, str)
            else None,
            role_path,
        )
        if problem:
            problems.append(problem)
    worker_model = get(values, "roles.worker.model")
    if (
        isinstance(reviewer_model, str)
        and isinstance(worker_model, str)
        and same_model(reviewer_model, worker_model)
    ):
        warnings.append("roles.reviewer.model 与 roles.worker.model 相同，评审视角的独立性下降")


def reviewer_problem(reviewer: str, model: str | None, role_path: str) -> str | None:
    caps = SESSIONS[reviewer]
    missing = [
        name
        for name, ok in (
            ("oneshot", caps.oneshot),
            ("direct", caps.execution == "direct"),
            ("read_only_enforced", caps.read_only_enforced),
        )
        if not ok
    ]
    if missing:
        return f"{role_path}: {reviewer} 不能做评审器（缺少 {', '.join(missing)}）"
    if (
        reviewer == "claude-headless"
        and model is not None
        and model not in CLAUDE_ALIASES
        and not model.startswith("claude-")
    ):
        model_path = role_path.rpartition(".")[0] + ".model"
        return (
            f"{model_path}: {reviewer} 的模型须为 Claude 模型 ID（claude-…）"
            f"或别名 {'、'.join(CLAUDE_ALIASES)} 之一（CC004 §4）"
        )
    return None


def _validate_worker_caps(values: dict[str, Any], problems: list[str], worker: str) -> None:
    """Checks by the worker adapter's capabilities, never its name (DN049 §3.7)."""
    caps = SESSIONS[worker]
    spare = get(values, "scheduling.spare")
    spare_on = isinstance(spare, dict) and cast("dict[str, Any]", spare).get("enabled")
    count = get(values, "scheduling.spare.count")
    if spare_on and not caps.move_into_dir and isinstance(count, int) and count > 0:
        problems.append(
            f"scheduling.spare.count: {worker} 的会话不能移到另一个目录（move_into_dir），"
            "没有备用会话池：count 须为 0 或关闭 scheduling.spare.enabled"
        )
    if caps.host_worktree:
        remote_refs: dict[str, Any] = get(values, "repositories", {}) or {}
        for name, repo in remote_refs.items():
            if not isinstance(repo, dict):
                continue
            fields = cast("dict[str, Any]", repo)
            base, remote = fields.get("base_ref"), str(fields.get("remote") or "origin")
            if isinstance(base, str) and base and not base.startswith(f"{remote}/"):
                problems.append(
                    f"repositories.{name}.base_ref: {worker} 由宿主以远程分支为基线新建 "
                    f"worktree，须是 {remote}/<分支>（DN049 §3.2）"
                )


def _validate_host(values: dict[str, Any], problems: list[str], sources: dict[str, str]) -> None:
    """Checks by the host integration's capabilities (DN049 §3.7, §3.9, §11)."""
    name = get(values, "plugins.host_integration")
    if not isinstance(name, str) or name not in HOST_INTEGRATIONS:
        return
    from tsw.plugins import registry  # noqa: PLC0415 - the plugins import this module

    caps = registry.host(name).capabilities()
    if get(values, "update.auto_on_app_close") is True and not caps.update_on_app_close:
        problems.append(
            f"update.auto_on_app_close: 宿主 {name} 没有可守候的应用（update_on_app_close），"
            "须为 false"
        )
    if sources.get("update.reload") == "default" and caps.mcp_reload:
        # Hosts that reload MCP in place (CP030 §2) default to ``reload_mcp`` even on data
        # directories initialized before this mode existed; explicit settings are kept.
        values["update"]["reload"] = "reload_mcp"
        sources["update.reload"] = "derived"
    elif get(values, "update.reload") == "reload_mcp" and not caps.mcp_reload:
        problems.append(
            f"update.reload: 宿主 {name} 不支持原地重载 MCP（mcp_reload），不能设为 reload_mcp"
        )


def _removed(where: str, name: str) -> str:
    """How to move off a session adapter this version removed (DN004 §3.2)."""
    instead = REMOVED_SESSIONS[name]
    return (
        f"{where}: 会话适配器 {name} 已删除（评审器改由 tsw 启动，T331），改为 {instead}："
        f"roles.reviewer.session 与 plugins.sessions 中的 {name} 都换成 {instead}，"
        "模型别名（如 sonnet）可以沿用"
    )


def _validate_input(values: dict[str, Any], problems: list[str], sources: dict[str, str]) -> None:
    loaded = [c for c in get(values, "plugins.human_channels", []) or [] if c in CHANNELS]
    answering = [c for c in loaded if CHANNELS[c].request_response]
    channels = get(values, "input.channels")
    if channels is None:
        values.setdefault("input", {})["channels"] = answering
        sources["input.channels"] = "derived"  # from plugins.human_channels
    elif isinstance(channels, list):
        for name in channels:
            if name not in loaded:
                problems.append(f"input.channels: {name} 未在 plugins.human_channels 中加载")
            elif not CHANNELS[name].request_response:
                problems.append(f"input.channels: {name} 不能接收答复（不是 request_response）")
    if get(values, "input.decision_digest.enabled") is True:
        channel = get(values, "input.decision_digest.channel")
        if channel is None:
            problems.append("input.decision_digest.channel: 启用决定摘要时必须设置")
        elif channel != "local" and (channel not in loaded or not CHANNELS[channel].notify):
            problems.append(
                f"input.decision_digest.channel: {channel} 不是已加载且支持 notify 的渠道"
            )


def _validate_paths(values: dict[str, Any], problems: list[str], home: Home) -> None:
    templates = [("roles.worker.prompt_template", get(values, "roles.worker.prompt_template"))]
    templates += [
        (f"review.prompt_templates.{kind}", get(values, f"review.prompt_templates.{kind}"))
        for kind in ("code", "design", "research")
    ]
    templates.append(("review.output_schema", get(values, "review.output_schema")))
    for dotted, value in templates:
        if isinstance(value, str) and not resolve_path(home, value).is_file():
            problems.append(f"{dotted}: 文件不存在 {value}")


def lease_minutes(config: EffectiveConfig) -> int:
    """The lease length; the default while the configuration is invalid, so that an orchestrator
    can still hold the lease it needs to repair the configuration (DN003 §7.1)."""
    source = config.values if config.valid else DEFAULTS
    return int(get(source, "scheduling.lease_minutes"))


def resolve_path(home: Home, value: str) -> Path:
    """Absolute paths stay; ``~`` expands; other paths are relative to the data directory."""
    path = Path(value).expanduser()
    return path if path.is_absolute() else home.root / path


def _validate_repositories(values: dict[str, Any], problems: list[str], home: Home) -> None:
    repositories: dict[str, Any] = get(values, "repositories", {}) or {}
    accounts: dict[str, Any] = get(values, "accounts", {}) or {}
    for name, account in accounts.items():
        config_dir = get(account, "auth.config_dir") if isinstance(account, dict) else None
        if isinstance(config_dir, str):
            resolved = resolve_path(home, config_dir).resolve()
            if resolved.is_relative_to(home.root.resolve()):
                problems.append(f"accounts.{name}.auth.config_dir: 凭据目录必须位于数据目录之外")
    seen: dict[str, str] = {name: name for name in repositories}
    for name, repo in repositories.items():
        if not isinstance(repo, dict):
            continue
        delivery = repo.get("delivery")
        if isinstance(delivery, dict) and delivery.get("merge") is True:
            slug = repo.get("repository")
            if not (isinstance(slug, str) and REPOSITORY_SLUG.match(slug)):
                # Merge commands are checked against it: a worker may merge only into the
                # repository its task belongs to (DN002 §3.6).
                problems.append(
                    f"repositories.{name}.repository: delivery.merge 需要写明仓库（owner/name）"
                )
        profile = repo.get("auth_profile")
        if profile is not None:
            account = accounts.get(profile)
            if not isinstance(account, dict):
                problems.append(f"repositories.{name}.auth_profile: accounts 中没有 {profile}")
            else:
                for key in ("provider", "host"):
                    if (
                        repo.get(key) is not None
                        and account.get(key) is not None
                        and repo.get(key) != account.get(key)
                    ):
                        problems.append(
                            f"repositories.{name}.{key}: 与账号 {profile} 的 {key} 不一致"
                        )
        for alias in repo.get("aliases", []) or []:
            owner = seen.get(alias)
            if owner is not None and owner != name:
                problems.append(f"repositories.{name}.aliases: {alias} 已被 {owner} 使用")
            seen[str(alias)] = name
        _validate_repo_issues(values, name, repo, problems)


def _validate_repo_issues(
    values: dict[str, Any], name: str, repo: dict[str, Any], problems: list[str]
) -> None:
    """Validate ``repositories.<id>.issues`` (DN050 §2, DN003 §4)."""
    issues = repo.get("issues")
    if not isinstance(issues, dict):
        return
    interval = get(values, "routine.interval_minutes")
    every = issues.get("every_minutes")
    if (
        isinstance(every, int)
        and not isinstance(every, bool)
        and isinstance(interval, int)
        and not isinstance(interval, bool)
        and every < interval
    ):
        problems.append(
            f"repositories.{name}.issues.every_minutes: "
            f"不能小于 routine.interval_minutes（{interval}）"
        )
    since = issues.get("since")
    if isinstance(since, str):
        raw_since = since.strip()
        if raw_since.endswith(("Z", "z")):
            raw_since = raw_since[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw_since)
        except ValueError:
            parsed = None
        if parsed is None or parsed.tzinfo is None:
            problems.append(
                f"repositories.{name}.issues.since: "
                "须为带时区的 ISO 8601 时间戳（如 2026-12-10T00:00:00Z）"
            )
    if issues.get("watch") is True:
        provider = repo.get("provider")
        if provider is not None and provider != "github":
            problems.append(
                f"repositories.{name}.issues.watch: 只支持 GitHub 仓库（provider 为 github 或未设）"
            )
        slug = repo.get("repository")
        if not (isinstance(slug, str) and REPOSITORY_SLUG.match(slug)):
            problems.append(
                f"repositories.{name}.repository: issues.watch 需要写明仓库（owner/name）"
            )
        profile = repo.get("auth_profile")
        if isinstance(profile, str) and profile:
            account_entry = (get(values, "accounts", {}) or {}).get(profile)
            if isinstance(account_entry, dict):
                login = account_entry.get("account")
                if not isinstance(login, str) or not login.strip():
                    problems.append(
                        f"repositories.{name}.auth_profile: issues.watch 指定了账号配置 "
                        f"{profile}，但 accounts.{profile}.account 为空"
                    )


def self_review_mode(
    config: EffectiveConfig, repo: str | None, override: str | None = None
) -> tuple[str, str]:
    """Resolve self-review in task, primary repository, global order (DN004 §9)."""
    if override is not None:
        if override not in SELF_REVIEW:
            raise rejected(
                "task.self_review 无效", reason="invalid_input", field="task.self_review"
            )
        return override, "task"
    name = resolve_repository(config, repo) if repo else None
    if name is not None:
        # Indexed by the whole ID: a repository ID may contain dots (DN003 §7.2).
        entry = (config.get("repositories", {}) or {}).get(name)
        mode = entry.get("self_review") if isinstance(entry, dict) else None
        if mode in SELF_REVIEW:
            return str(mode), f"repositories.{name}.self_review"
    mode = config.get("review.self_review")
    return (str(mode) if mode in SELF_REVIEW else "required"), "review.self_review"


# The cap on a repository's concurrently running code tasks when it sets none (DN040,
# T392): the user's "默认是2". A deliberate change from before, when nothing was capped.
DEFAULT_MAX_CODE_TASKS = 2


def max_code_tasks(config: EffectiveConfig, name: str) -> tuple[int, str]:
    """The repository's cap on concurrently running code tasks (DN002 G-CAP) and where it came
    from: ``repositories.<id>.scheduling.max_code_tasks``, or the default 2."""
    # Indexed by the whole ID: a repository ID may contain dots (DN003 §7.2).
    entry = (config.get("repositories", {}) or {}).get(name)
    scheduling = entry.get("scheduling") if isinstance(entry, dict) else None
    value = scheduling.get("max_code_tasks") if isinstance(scheduling, dict) else None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value, f"repositories.{name}.scheduling.max_code_tasks"
    return DEFAULT_MAX_CODE_TASKS, "default"


def resolve_repository(config: EffectiveConfig, name_or_alias: str) -> str | None:
    repositories: dict[str, Any] = config.get("repositories", {}) or {}
    if name_or_alias in repositories:
        return name_or_alias
    for name, repo in repositories.items():
        if isinstance(repo, dict) and name_or_alias in (repo.get("aliases") or []):
            return name
    return None
