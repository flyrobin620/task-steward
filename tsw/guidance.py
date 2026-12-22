"""Model-series conditional guidance and per-task worker model overrides (DN051).

Provides:
- Per-task ``worker`` validation, resolution, and description (``model``, ``effort``,
  ``author_model``), symmetric with ``tsw.review.selection``.
- Deterministic, model-series conditional guidance for ``brief.md`` and
  ``review/rK-request.md`` (built-in concise Trust Boundary & anti-over-defense texts
  or data-directory file overrides), disabled by default in ``DEFAULTS`` to preserve
  existing behavior on upgrade (docs/development/compatibility.md).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, cast

from tsw.config import EFFORTS, MODEL_ID, EffectiveConfig, resolve_path
from tsw.errors import rejected
from tsw.home import Home

WORKER_FIELDS = ("model", "effort", "author_model")
LAUNCH_FIELDS = ("model", "effort")
GUIDANCE_KINDS = ("research", "design", "code")
GUIDANCE_SLOTS = ("author_brief", "review_of_author", "as_reviewer")
BUILTIN_PREFIX = "builtin:"

# Built-in concise rule texts converged with the user and verified in T524 (DN051 §3).
BUILTINS: dict[str, str] = {
    "gpt-trust-boundary": "\n".join(
        [
            "## 安全与信任边界约束（GPT 系列 · design / code）",
            "",
            "1. **先正面划边界，再写任何安全逻辑**：凡涉及进程、文件、IPC、凭据、"
            "认证、权限或系统配置，必须先显式写出两件事：",
            "   - **Trust Boundary（信任边界）**：不可信与可信的交界在哪"
            "（如 Remote ↔ Devbox Entra/MISE、Browser ↔ Loopback Host/Origin、"
            "普通用户 ↔ 低完整性沙箱/提权管理员）。",
            "   - **Trusted Zone（边界内可信范围）**：与本组件处于**同一边界、"
            "同一权限级别**的全部主体（本机同用户进程、用户自定义配置、"
            "安装后修改的计划任务、测试用 dummy 二进制）。",
            "2. **边界公理：防御只建在边界上，不建在边界内**。边界内同权限攻击者"
            "本就能直接篡改入口代码；因此**不为唯一目的仅限抵抗同权限主体的场景**"
            "自建防篡改（如强制验签防本地假冒二进制、防同用户 TOCTOU 句柄钉锁、"
            "持续回读比对安装后用户 SID/配置），避免误杀用户 by-design 用法"
            "（如 dummy binary 测试、真实域/Entra 环境）。",
            "3. **边界内允许什么**：仅保留**防诚实犯错 / 防写坏数据**的简单保护"
            "（如安装时检查同名冲突、单写者锁防并发写坏库）以及测试隔离守卫，"
            "不得拦死用户合理自定义或测试替身。若确需破例，必须单列说明为何"
            "边界上拦不住、可能误杀什么，交用户拍板。",
        ]
    ),
    "review-gpt-overdefense": "\n".join(
        [
            "## 过度防御与信任边界反审清单（评审 GPT 产出 · 可阻断）",
            "",
            "1. **统一删除标准（仅纯同边界防篡改标 `high` 阻断）**：逐项核对"
            "设计/代码中的校验、锁、验签、ACL 与进程/身份核查——仅当某项措施的"
            "**唯一目的**是抵抗同边界同权限主体，且**不承担**真实跨界（跨网络/"
            "跨用户/跨权限与低完整性隔离）、诚实操作防错/防写坏数据、测试隔离或"
            "用户已批准例外时，标为 `high` 阻断并要求**删除该机制**"
            "（不要仅靠补一句“遵循本机可信”放行）。",
            "2. **混合用途先保目标、再简化实现**：若某校验同时承担真实跨界或测试"
            "隔离目标，不得因误杀盲目整条删除，应保留核心不变量并将实现简化到"
            "最小必要面。",
            "3. **误杀是重审边界的触发器**：编码或真机/CI 验证中一旦现有防线触发"
            "误杀，先对照 Trust Boundary 表复核该防线属于“纯同边界防篡改”还是"
            "“合法跨界/隔离”：属前者则**禁止打白名单补丁保防线**，停下向用户"
            "提议直接删除；属后者则保留目标并修正判定。",
            "4. **正反短例**：",
            "   - *应删除*：强制校验本机 `codex.exe` OpenAI Authenticode 签名"
            "拒收 dummy binary，或安装后持续回读比对计划任务 SID 字符串"
            " → 同权限边界内徒劳且误杀，直接删。",
            "   - *保留目标、修正实现*：测试零接触守卫（防碰真实 `~/.codex`）"
            "或防低完整性/提权越界检查在 CI High-Integrity runner 上误报"
            " → 承担真实隔离/跨权限边界，保留不变量并修正判定，不整条删除。",
        ]
    ),
    "gpt-reviewer-boundary": "\n".join(
        [
            "## 评审边界约束（GPT 评审者）",
            "",
            "- 与执行/反审规则保持同一前提：严格遵守仓库既有的 Trust Boundary 与"
            "“同边界同权限主体默认互信”原则。",
            "- **不得**针对边界内同权限主体（本机同用户进程、本地自定义或 dummy "
            "二进制、安装后用户手工修改的配置/计划任务）提出唯一目的仅为防篡改的"
            "阻断意见（`critical` / `high`，如要求强制本地二进制验签、同用户 "
            "TOCTOU 句柄钉锁或持续回读校验用户 SID）；除非该缺陷可跨越明确边界"
            "（远程未鉴权、跨用户、低完整性/提权越界、浏览器跨源、凭据泄露）、"
            "破坏测试隔离、违反用户已批准契约，或会导致诚实操作下的数据损坏。",
        ]
    ),
}


def default_gpt_preset() -> dict[str, Any]:
    """Built-in ``model_guidance`` preset written by ``tsw setup`` for new installs (DN051 §4)."""
    return {
        "enabled": True,
        "series": {
            "gpt": {
                "match_prefixes": ["gpt-"],
                "kinds": ["design", "code"],
                "author_brief": "builtin:gpt-trust-boundary",
                "review_of_author": "builtin:review-gpt-overdefense",
                "as_reviewer": "builtin:gpt-reviewer-boundary",
            }
        },
    }


def validate_worker(raw: Any) -> dict[str, str]:
    """Check a task's ``worker`` override (``model``, ``effort``, ``author_model``)."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise rejected(
            "worker 必须是包含 model / effort / author_model 的对象",
            reason="invalid_input",
            field="worker",
        )
    data = cast("Mapping[str, Any]", raw)
    extra = sorted(str(k) for k in data if k not in WORKER_FIELDS)
    if extra:
        raise rejected(
            f"worker 包含不支持的字段：{'、'.join(extra)}",
            reason="invalid_input",
            field="worker",
            extra=extra,
        )
    given: dict[str, str] = {}
    for field in WORKER_FIELDS:
        value = data.get(field)
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            raise rejected(
                f"worker.{field} 必须是非空字符串",
                reason="invalid_input",
                field=f"worker.{field}",
            )
        cleaned = value.strip()
        if field == "effort":
            if cleaned not in EFFORTS:
                raise rejected(
                    f"worker.effort 必须是 {'、'.join(EFFORTS)} 之一",
                    reason="invalid_input",
                    field="worker.effort",
                    effort=cleaned,
                )
        elif not MODEL_ID.match(cleaned):
            raise rejected(
                f"worker.{field} 不是有效的模型名称：{cleaned}",
                reason="invalid_input",
                field=f"worker.{field}",
                model=cleaned,
            )
        given[field] = cleaned
    return given


def worker_overrides(row: Mapping[str, Any]) -> dict[str, str]:
    """The task's recorded ``worker`` overrides from a projection row."""
    raw: Any = row.get("worker")
    if isinstance(raw, str):
        try:
            loaded: Any = json.loads(raw)
        except ValueError:
            return {}
        if not isinstance(loaded, Mapping):
            return {}
        mapping = cast("Mapping[str, Any]", loaded)
    elif isinstance(raw, Mapping):
        mapping = cast("Mapping[str, Any]", raw)
    else:
        return {}
    return {
        field: str(mapping[field]).strip()
        for field in WORKER_FIELDS
        if isinstance(mapping.get(field), str) and str(mapping[field]).strip()
    }


def resolve_worker(config: EffectiveConfig, row: Mapping[str, Any]) -> dict[str, str]:
    """Launch ``model`` and ``effort`` for a new attempt (single source of truth, DN051 §2)."""
    given = worker_overrides(row)
    return {
        "model": given.get("model") or str(config.get("roles.worker.model")),
        "effort": given.get("effort") or str(config.get("roles.worker.effort")),
    }


def effective_worker_model(
    config: EffectiveConfig,
    row: Mapping[str, Any],
    attempt_row: Mapping[str, Any] | None = None,
) -> str:
    """Running session model: frozen ``attempts.worker_model`` first, else task/global."""
    if attempt_row is not None:
        frozen = attempt_row.get("worker_model")
        if isinstance(frozen, str) and frozen.strip():
            return frozen.strip()
    return resolve_worker(config, row)["model"]


def effective_author_model(
    config: EffectiveConfig,
    row: Mapping[str, Any],
    attempt_row: Mapping[str, Any] | None = None,
) -> str:
    """Author model for guidance matching (DN051 §2): explicit ``author_model`` > frozen
    attempt launch model > task ``worker.model`` > global ``roles.worker.model``."""
    given = worker_overrides(row)
    if "author_model" in given:
        return given["author_model"]
    return effective_worker_model(config, row, attempt_row)


def describe_worker(
    config: EffectiveConfig,
    row: Mapping[str, Any],
    attempt_row: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Structured worker model summary for ``task_read`` and ``context_task``."""
    given = worker_overrides(row)
    resolved = resolve_worker(config, row)
    frozen_model = (
        str(attempt_row["worker_model"]).strip()
        if attempt_row is not None
        and isinstance(attempt_row.get("worker_model"), str)
        and str(attempt_row["worker_model"]).strip()
        else None
    )
    frozen_effort = (
        str(attempt_row["worker_effort"]).strip()
        if attempt_row is not None
        and isinstance(attempt_row.get("worker_effort"), str)
        and str(attempt_row["worker_effort"]).strip()
        else None
    )
    model = frozen_model or resolved["model"]
    effort = frozen_effort or resolved["effort"]
    author = given.get("author_model") or model
    model_source = "attempt" if frozen_model else ("task" if "model" in given else "roles.worker")
    effort_source = (
        "attempt" if frozen_effort else ("task" if "effort" in given else "roles.worker")
    )
    author_source = "task" if "author_model" in given else model_source
    return {
        "model": model,
        "effort": effort,
        "author_model": author,
        "override": given,
        "sources": {
            "model": model_source,
            "effort": effort_source,
            "author_model": author_source,
        },
    }


def matches_series(model: str | None, prefixes: Sequence[str]) -> bool:
    """Case-insensitive prefix match for a model ID against a series' prefixes."""
    if not model:
        return False
    normalized = model.strip().lower()
    if not normalized:
        return False
    return any(
        bool(prefix.strip()) and normalized.startswith(prefix.strip().lower())
        for prefix in prefixes
    )


def resolve_template(home: Home, spec: str) -> str:
    """Resolve ``builtin:<id>`` or a file path relative to ``home``."""
    if spec.startswith(BUILTIN_PREFIX):
        key = spec[len(BUILTIN_PREFIX) :]
        if key not in BUILTINS:
            raise ValueError(f"未知的内置模型指引模板：{spec}")
        return BUILTINS[key].strip()
    return resolve_path(home, spec).read_text(encoding="utf-8").strip()


def _series_entries(config: EffectiveConfig, kind: str) -> list[Mapping[str, Any]]:
    if not config.get("model_guidance.enabled"):
        return []
    raw_series = config.get("model_guidance.series")
    if not isinstance(raw_series, Mapping):
        return []
    series = cast("Mapping[str, Any]", raw_series)
    out: list[Mapping[str, Any]] = []
    for name in sorted(series):
        raw_entry = series[name]
        if not isinstance(raw_entry, Mapping):
            continue
        entry = cast("Mapping[str, Any]", raw_entry)
        kinds = entry.get("kinds") or ()
        if kind in kinds:
            out.append(entry)
    return out


def _append_unique(parts: list[str], seen: set[str], home: Home, spec: Any) -> None:
    if not isinstance(spec, str) or not spec.strip():
        return
    text = resolve_template(home, spec.strip())
    if text and text not in seen:
        seen.add(text)
        parts.append(text)


def _prefixes(entry: Mapping[str, Any]) -> list[str]:
    raw = entry.get("match_prefixes")
    if not isinstance(raw, list):
        return []
    return [item for item in cast("list[Any]", raw) if isinstance(item, str) and item.strip()]


def brief_sections(
    home: Home,
    config: EffectiveConfig,
    row: Mapping[str, Any],
    attempt_row: Mapping[str, Any] | None = None,
) -> str:
    """Conditional model-series guidance injected into ``brief.md`` (DN051 §3)."""
    kind = str(row.get("kind") or "")
    entries = _series_entries(config, kind)
    if not entries:
        return ""
    worker_model = effective_worker_model(config, row, attempt_row)
    author_model = effective_author_model(config, row, attempt_row)
    parts: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        prefixes = _prefixes(entry)
        if not prefixes:
            continue
        if matches_series(author_model, prefixes):
            _append_unique(parts, seen, home, entry.get("author_brief"))
            # Supervision mode: worker model is outside this series while author_model is inside
            # (e.g. Neon worker supervising Codex CLI gpt-*), so the worker also gets the
            # counter-review rubric directly in its brief.
            if not matches_series(worker_model, prefixes):
                _append_unique(parts, seen, home, entry.get("review_of_author"))
    if not parts:
        return ""
    return "\n\n".join(parts) + "\n\n"


def review_sections(
    home: Home,
    config: EffectiveConfig,
    row: Mapping[str, Any],
    *,
    reviewer_model: str,
    attempt_row: Mapping[str, Any] | None = None,
) -> str:
    """Conditional model-series guidance injected into ``review/rK-request.md`` (DN051 §3)."""
    kind = str(row.get("kind") or "")
    entries = _series_entries(config, kind)
    if not entries:
        return ""
    author_model = effective_author_model(config, row, attempt_row)
    parts: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        prefixes = _prefixes(entry)
        if not prefixes:
            continue
        author_matches = matches_series(author_model, prefixes)
        reviewer_matches = matches_series(reviewer_model, prefixes)
        if author_matches and not reviewer_matches:
            _append_unique(parts, seen, home, entry.get("review_of_author"))
        if reviewer_matches:
            _append_unique(parts, seen, home, entry.get("as_reviewer"))
    if not parts:
        return ""
    return "\n\n".join(parts)
