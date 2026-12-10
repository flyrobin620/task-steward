"""Unit tests for GitHub issue scheduled scanning and claiming (DN050, UC-ROUTINE-004)."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from tsw import confedit
from tsw.config import DEFAULTS, EffectiveConfig, load_config
from tsw.home import Home
from tsw.machine import issue_scan

UC = "UC-ROUTINE-004"


def _cfg(home: Home, repo_override: dict[str, Any]) -> EffectiveConfig:
    layer: dict[str, Any] = {
        "version": 1,
        "repositories": {"demo": repo_override},
    }
    return load_config(home, main_layer=layer)


@pytest.mark.use_case(UC)
def test_config_validation_for_repo_issues(home: Home) -> None:
    good = _cfg(
        home,
        {
            "provider": "github",
            "repository": "org/demo",
            "issues": {
                "watch": True,
                "every_minutes": 60,
                "since": "2026-12-10T00:00:00Z",
                "authors": ["Alice"],
            },
        },
    )
    assert good.valid, good.problems

    # Missing repository slug when watch=true.
    missing_slug = _cfg(home, {"provider": "github", "issues": {"watch": True}})
    assert any("issues.watch 需要写明仓库" in p for p in missing_slug.problems)

    # Non-GitHub provider refused when watch=true.
    bad_provider = _cfg(
        home, {"provider": "azure-devops", "repository": "org/demo", "issues": {"watch": True}}
    )
    assert any("只支持 GitHub 仓库" in p for p in bad_provider.problems)

    # every_minutes below routine.interval_minutes (default 10) or > 1440 refused.
    too_fast = _cfg(home, {"repository": "org/demo", "issues": {"watch": True, "every_minutes": 5}})
    assert any("不能小于 routine.interval_minutes" in p for p in too_fast.problems)
    too_slow = _cfg(
        home, {"repository": "org/demo", "issues": {"watch": True, "every_minutes": 1441}}
    )
    assert any("不能大于 1440" in p for p in too_slow.problems)

    # since without timezone or invalid format refused.
    naive_since = _cfg(
        home, {"repository": "org/demo", "issues": {"watch": True, "since": "2026-12-10T00:00:00"}}
    )
    assert any("带时区的 ISO 8601" in p for p in naive_since.problems)
    bad_since = _cfg(
        home, {"repository": "org/demo", "issues": {"watch": True, "since": "not-a-date"}}
    )
    assert any("带时区的 ISO 8601" in p for p in bad_since.problems)

    # Explicit auth_profile missing account is refused when watch=true.
    missing_acct = load_config(
        home,
        main_layer={
            "version": 1,
            "accounts": {"gh-empty": {"provider": "github", "host": "github.com"}},
            "repositories": {
                "demo": {
                    "provider": "github",
                    "repository": "org/demo",
                    "auth_profile": "gh-empty",
                    "issues": {"watch": True},
                }
            },
        },
    )
    assert any("account 为空" in p for p in missing_acct.problems)


@pytest.mark.use_case(UC)
def test_issues_config_is_a_permission_key() -> None:
    before = copy.deepcopy(DEFAULTS)
    before["repositories"] = {"example-app": {"repository": "example-org/example-app"}}
    after = copy.deepcopy(before)
    after["repositories"]["example-app"]["issues"] = {"watch": True, "every_minutes": 60}
    changed = confedit.changed_keys(before, after)
    perm = confedit.permission_keys(before, after, changed)
    assert perm


@pytest.mark.use_case(UC)
def test_due_interval_and_lower_bound() -> None:
    entry = {"repo": "workdeck", "every_minutes": 60, "since": "2026-12-10T00:00:00Z"}
    assert issue_scan.due(entry, None, "2026-12-10T08:00:00Z", 10) is True
    assert issue_scan.due(entry, "bad", "2026-12-10T08:00:00Z", 10) is True
    # 54 minutes elapsed < 60 - 5 -> not due.
    assert issue_scan.due(entry, "2026-12-10T07:06:00Z", "2026-12-10T08:00:00Z", 10) is False
    # 55 minutes elapsed >= 60 - 5 -> due.
    assert issue_scan.due(entry, "2026-12-10T07:05:00Z", "2026-12-10T08:00:00Z", 10) is True

    # No since, no baseline -> origin None, probe at now.
    origin, lower = issue_scan.lower_bound_for({"since": None}, None, None, "2026-12-10T08:00:00Z")
    assert origin is None and lower == "2026-12-10T08:00:00Z"

    # With since and recent last_read -> max(since, last_read - 1h).
    origin, lower = issue_scan.lower_bound_for(
        entry, None, "2026-12-10T05:00:00Z", "2026-12-10T08:00:00Z"
    )
    assert origin == "2026-12-10T00:00:00Z" and lower == "2026-12-10T04:00:00Z"

    # Non-Z timezone offset and fractional seconds in since (F1 regression).
    offset_entry = {
        "repo": "example-app",
        "every_minutes": 60,
        "since": "2026-12-10T08:00:00+08:00",
    }
    origin, lower = issue_scan.lower_bound_for(offset_entry, None, None, "2026-12-10T10:00:00Z")
    assert origin == "2026-12-10T08:00:00+08:00" and lower == "2026-12-10T00:00:00Z"

    frac_entry = {"repo": "example-app", "every_minutes": 60, "since": "2026-12-10T00:00:00.500z"}
    origin, lower = issue_scan.lower_bound_for(frac_entry, None, None, "2026-12-10T10:00:00Z")
    assert origin == "2026-12-10T00:00:00.500z" and lower == "2026-12-10T00:00:00Z"

    picked = issue_scan.select_issues(
        [
            {
                "number": 1,
                "state": "open",
                "title": "Before +08:00 cutoff",
                "user": {"login": "alice"},
                "created_at": "2026-12-09T23:59:59Z",
            },
            {
                "number": 2,
                "state": "open",
                "title": "At +08:00 cutoff",
                "user": {"login": "alice"},
                "created_at": "2026-12-10T00:00:00Z",
            },
        ],
        origin="2026-12-10T08:00:00+08:00",
        authors=[],
        seen=set(),
        host="github.com",
        repository="o/r",
    )
    assert [i["number"] for i in picked] == [2]


@pytest.mark.use_case(UC)
def test_select_issues_filtering_truncation_and_ordering() -> None:
    long_body = "x" * 450
    raw = [
        # PR -> skipped
        {
            "number": 10,
            "state": "open",
            "title": "PR",
            "user": {"login": "alice"},
            "created_at": "2026-12-10T07:00:00Z",
            "pull_request": {"url": "https://api.github.com/repos/o/r/pulls/10"},
        },
        # Closed -> skipped
        {
            "number": 11,
            "state": "closed",
            "title": "Closed",
            "user": {"login": "alice"},
            "created_at": "2026-12-10T07:00:00Z",
        },
        # Before origin -> skipped
        {
            "number": 12,
            "state": "open",
            "title": "Old",
            "user": {"login": "alice"},
            "created_at": "2026-12-09T23:59:59Z",
        },
        # Already seen -> skipped
        {
            "number": 13,
            "state": "open",
            "title": "Seen",
            "user": {"login": "alice"},
            "created_at": "2026-12-10T06:00:00Z",
        },
        # Author not in whitelist -> skipped
        {
            "number": 14,
            "state": "open",
            "title": "Other author",
            "user": {"login": "bob"},
            "created_at": "2026-12-10T06:30:00Z",
        },
        # Valid newer issue with long body
        {
            "number": 92,
            "state": "open",
            "title": "Default select running",
            "user": {"login": "Alice"},
            "created_at": "2026-12-10T07:17:00Z",
            "html_url": "https://github.com/o/r/issues/92",
            "labels": [{"name": "bug"}],
            "comments": 2,
            "body": long_body,
        },
        # Valid earlier issue -> should sort before #92
        {
            "number": 90,
            "state": "open",
            "title": "Earlier issue",
            "user": {"login": "alice"},
            "created_at": "2026-12-10T05:00:00Z",
            "labels": [],
            "comments": 0,
            "body": "short body",
        },
    ]
    picked = issue_scan.select_issues(
        raw,
        origin="2026-12-10T00:00:00Z",
        authors=["alice"],
        seen={13},
        host="github.com",
        repository="o/r",
    )
    assert [i["number"] for i in picked] == [90, 92]
    assert picked[0]["body"] == "short body"
    assert "truncated" not in picked[0]
    assert picked[1]["truncated"] is True
    assert picked[1]["length"] == 450
    assert len(picked[1]["body"]) == 400
    assert picked[1]["comments"] == 2
    assert picked[1]["labels"] == ["bug"]


@pytest.mark.use_case(UC)
def test_claim_marker_parsing_and_forward_message() -> None:
    body = (
        '<!-- tsw-claim: {"claim_id":"abc123","account":"dev",'
        '"claimed_at":"2026-12-10T08:00:00Z"} -->\n'
        "已由 TaskSteward（@dev）承接处理。"
    )
    parsed = issue_scan.parse_claim_marker(body)
    assert parsed is not None and parsed["claim_id"] == "abc123"
    assert issue_scan.parse_claim_marker("plain comment") is None
    assert issue_scan.parse_claim_marker("<!-- tsw-claim-withdrawn: {} -->") is None

    events = [
        {
            "type": "routine.issue_seen",
            "data": {
                "repo": "example-app",
                "repository": "example-org/example-app",
                "number": 92,
                "title": "Default select running",
                "author": "alice",
                "url": "https://github.com/example-org/example-app/issues/92",
                "created_at": "2026-12-10T07:17:00Z",
                "labels": [],
                "comments": 1,
                "body": "details",
                "truncated": True,
                "length": 500,
            },
        }
    ]
    msg = issue_scan.forward_text(
        "example-app", "example-org/example-app", "github.com", events, truncated_pages=True
    )
    assert msg.startswith(
        "TaskSteward 例行项 issue-scan：仓库 example-app（example-org/example-app）"
    )
    assert "外部数据" in msg
    assert "issue_claim" in msg
    assert "issue_handle" in msg
    assert "评论数：1" in msg
    assert "分页上限" in msg
    assert "共 500 个字符，已截断" in msg
