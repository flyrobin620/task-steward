"""Task overrides and the reviewer's immutable round evidence (DN003 §3.1, DN004 §3.2)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any, cast

from tsw.config import EFFORTS, MODEL_ID, EffectiveConfig, reviewer_problem, self_review_mode
from tsw.errors import rejected
from tsw.plugins.catalog import SESSIONS
from tsw.review import claude, copilot
from tsw.review.codex import ReviewRun, run_review

Reviewer = Callable[..., ReviewRun]
REVIEWERS: dict[str, Reviewer] = {
    "codex-app-server": run_review,
    "claude-headless": claude.run_review,
    "copilot-cli": copilot.run_review,
}
FIELDS = ("session", "model", "effort")


def self_review(config: EffectiveConfig, row: Mapping[str, Any]) -> dict[str, str]:
    mode, source = self_review_mode(config, row["repo"], row["self_review"])
    return {"mode": mode, "source": source}


def describe_self_review(config: EffectiveConfig, row: Mapping[str, Any]) -> dict[str, Any]:
    return {"override": row["self_review"], **self_review(config, row)}


def overrides(row: Mapping[str, Any]) -> dict[str, str]:
    return json.loads(row["reviewer"])


def effective(config: EffectiveConfig, given: Mapping[str, str]) -> dict[str, str]:
    return {key: given.get(key, config.get(f"roles.reviewer.{key}")) for key in FIELDS}


def describe(config: EffectiveConfig, row: Mapping[str, Any]) -> dict[str, Any]:
    given = overrides(row)
    return {
        **effective(config, given),
        "override": given,
        "sources": {key: "task" if key in given else "roles.reviewer" for key in FIELDS},
    }


def validate(config: EffectiveConfig, value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        raise rejected("reviewer 必须是对象", reason="invalid_input", field="reviewer")
    given: dict[str, str] = {}
    for key, item in cast(Mapping[object, object], value).items():
        if key not in FIELDS or not isinstance(item, str) or not item.strip():
            raise rejected(
                "reviewer 只接受非空字符串 session、model、effort",
                reason="invalid_input",
                field=f"reviewer.{key}",
            )
        given[key] = item
    if not given:
        return given
    choice = effective(config, given)
    session, model = choice["session"], choice["model"]
    if session not in config.get("plugins.sessions") or session not in REVIEWERS:
        raise rejected(
            "必须选择 plugins.sessions 中已实现的只读评审器",
            reason="reviewer_not_configured",
            field="reviewer.session",
        )
    if not MODEL_ID.fullmatch(model):
        raise rejected("模型 ID 格式不正确", reason="invalid_input", field="reviewer.model")
    if choice["effort"] not in EFFORTS:
        raise rejected("无效的推理强度", reason="invalid_input", field="reviewer.effort")
    problem = reviewer_problem(session, model, "reviewer.session")
    if problem:
        raise rejected(problem, reason="invalid_input", field="reviewer")
    return given


def start(
    config: EffectiveConfig, row: Mapping[str, Any], requested: Mapping[str, Any]
) -> dict[str, Any]:
    given = validate(config, overrides(row))
    choice = effective(config, given)
    allowed = [choice["session"]]
    fallback = config.get("roles.reviewer.fallback_session")
    if not given and fallback and fallback not in allowed:
        allowed.append(fallback)
    session = requested.get("session")
    if session not in allowed or any(
        requested.get(key, choice[key]) != choice[key] for key in ("model", "effort")
    ):
        raise rejected(
            "评审器与本任务的配置不符", reason="reviewer_not_configured", allowed=allowed
        )
    if session != choice["session"]:
        problem = reviewer_problem(session, choice["model"], "reviewer.session")
        if problem:
            raise rejected(problem, reason="reviewer_not_configured", allowed=allowed)
    return {
        **choice,
        "session": session,
        "allowed_sessions": allowed,
    }


def matches(recorded: Mapping[str, Any], given: Mapping[str, str]) -> bool:
    session = recorded.get("session")
    if "allowed_sessions" not in recorded:
        # Before task overrides, review_start checked the then-current global configuration.
        return (
            not given
            and isinstance(session, str)
            and session in SESSIONS
            and reviewer_problem(session, None, "reviewer.session") is None
        )
    return session in recorded["allowed_sessions"] and all(
        recorded.get(key) == value for key, value in given.items()
    )
