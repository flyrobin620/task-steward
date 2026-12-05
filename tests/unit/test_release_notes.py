"""Release notes, the new-version notice and the preview's rule texts (T400, DN030 §3)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tsw.config import DEFAULTS, EffectiveConfig, load_config
from tsw.home import Home
from tsw.host import release_notes as rn
from tsw.host import update_notice as un
from tsw.host import update_plan as up
from tsw.host.version import REPO_ROOT
from tsw.hosts.claude_code.integration import AUTO_MODE_RULES

UC = "UC-HOST-014"
PLAN = "UC-HOST-009"


def _note(n: int, **extra: Any) -> dict[str, Any]:
    return {
        "n": n,
        "date": "2026-12-05",
        "kind": "feature",
        "zh": f"第 {n} 条",
        "en": f"note {n}",
        **extra,
    }


def _file(*notes: dict[str, Any]) -> str:
    return json.dumps({"notes": list(notes)}, ensure_ascii=False)


def _config(**update: Any) -> EffectiveConfig:
    values = json.loads(json.dumps(DEFAULTS))
    values["update"].update(update)
    return EffectiveConfig(values=values, sources={}, problems=[], warnings=[])


# ---------------------------------------------------------------------- the notes file


@pytest.mark.use_case(UC)
def test_the_repositorys_release_notes_file_is_well_formed() -> None:
    text = (REPO_ROOT / rn.PATH).read_text(encoding="utf-8")
    assert rn.problems(text) == []
    assert rn.newest(rn.parse(text)) >= 1


@pytest.mark.use_case(UC)
@pytest.mark.parametrize(
    ("notes", "found"),
    [
        ([_note(1), _note(3)], "编号应为 2"),
        ([_note(1), _note(1)], "编号应为 2"),
        ([_note(1, date="2026-12-06"), _note(2)], "早于前一条"),
        ([_note(1, date="2026/12/05")], "YYYY-MM-DD"),
        ([_note(1, kind="internal")], "kind"),
        ([_note(1, en="")], "缺少 en"),
        ([_note(1, zh="长" * 81)], "超过 80"),
        ([_note(1, en="x" * 161)], "超过 160"),
        ([_note(1, task="T1")], "未知字段"),
    ],
)
def test_a_malformed_notes_file_is_reported(notes: list[dict[str, Any]], found: str) -> None:
    assert any(found in problem for problem in rn.problems(_file(*notes)))


@pytest.mark.use_case(UC)
def test_an_unreadable_or_missing_file_has_no_notes() -> None:
    assert rn.parse(None) == [] and rn.parse("not json") == [] and rn.parse("[]") == []
    assert rn.problems("not json") and rn.problems("[]")
    assert [n["n"] for n in rn.parse(_file(_note(2), _note(1)))] == [1, 2]


@pytest.mark.use_case(UC)
def test_lines_are_newest_first_in_the_users_language() -> None:
    notes = rn.parse(_file(_note(1), _note(2, kind="fix")))
    assert rn.lines(notes, "zh") == [
        "[修复] 第 2 条（2026-12-05）",
        "[新功能] 第 1 条（2026-12-05）",
    ]
    assert rn.lines(notes, "en")[0] == "[Fixed] note 2 (2026-12-05)"
    assert rn.language_key("zh-CN") == "zh" and rn.language_key("en-US") == "en"
    assert rn.language_key("") == "en"


# ---------------------------------------------------------------------- when to check


@pytest.mark.use_case(UC)
@pytest.mark.parametrize(
    ("every", "state", "now", "due"),
    [
        ("daily", {}, "2026-12-05T00:00:00Z", True),
        ("daily", {"checked_at": "2026-12-04T01:00:00Z"}, "2026-12-05T00:00:00Z", False),
        ("daily", {"checked_at": "2026-12-04T00:00:00Z"}, "2026-12-05T00:00:00Z", True),
        ("weekly", {"checked_at": "2026-12-01T00:00:00Z"}, "2026-12-05T00:00:00Z", False),
        ("weekly", {"checked_at": "2026-11-28T00:00:00Z"}, "2026-12-05T00:00:00Z", True),
        ("off", {}, "2026-12-05T00:00:00Z", False),
        # An attempt that told nothing is retried after an hour, not a day.
        ("daily", {"attempted_at": "2026-12-04T23:30:00Z"}, "2026-12-05T00:00:00Z", False),
        ("daily", {"attempted_at": "2026-12-04T23:00:00Z"}, "2026-12-05T00:00:00Z", True),
        ("daily", {"checked_at": "damaged"}, "2026-12-05T00:00:00Z", True),
    ],
)
def test_a_check_is_due_by_the_configured_interval(
    every: str, state: dict[str, Any], now: str, due: bool
) -> None:
    assert un.due(state, _config(check=every), now) is due


@pytest.mark.use_case(UC)
def test_the_switch_keeps_any_check_from_starting(home: Home) -> None:
    assert un.start(home, _config(), [], {"TSW_UPDATE_CHECK": "off"}) is False
    assert un.load(home) == {}


@pytest.mark.use_case(UC)
@pytest.mark.parametrize("value", ["sometimes", True])
def test_update_check_takes_only_the_known_values(home: Home, value: Any) -> None:
    path = home.root / "config" / "task-steward.json"
    path.write_text(json.dumps({"version": 1, "update": {"check": value}}), encoding="utf-8")
    assert any("update.check" in p for p in load_config(home).problems)
    path.write_text(json.dumps({"version": 1, "update": {"check": "weekly"}}), encoding="utf-8")
    config = load_config(home)
    assert config.valid and config.get("update.check") == "weekly"


# ---------------------------------------------------------------------- what to tell


def _available(**extra: Any) -> dict[str, Any]:
    return {
        "outcome": "available",
        "target": "b" * 40,
        "target_date": "2026-12-06",
        "notes": [_note(2, kind="fix"), _note(3)],
        "how": "ask_update",
        **extra,
    }


@pytest.mark.use_case(UC)
def test_an_available_version_with_notes_is_told_once(home: Home) -> None:
    un.save(home, _available())
    told = un.take(home, "zh-CN")
    assert told is not None and told["how"] == "ask_update"
    assert [n["n"] for n in told["notes"]] == [3, 2] and all(n["new"] for n in told["notes"])
    assert told["notes"][0]["text"] == "第 3 条"
    assert "tsw 有新版本（2026-12-06）" in told["message"]
    assert "更新 tsw" in told["message"]
    # The same version is not told again.
    assert un.take(home, "zh-CN") is None
    assert un.load(home)["told_n"] == 3
    # A newer note is: everything not installed is listed, the new one marked.
    un.save(home, {**_available(notes=[_note(2), _note(3), _note(4)]), "told_n": 3})
    again = un.take(home, "zh-CN")
    assert again is not None
    assert [(n["n"], n["new"]) for n in again["notes"]] == [(4, True), (3, False), (2, False)]
    assert "（新）" in again["message"]


@pytest.mark.use_case(UC)
@pytest.mark.parametrize(
    "state",
    [
        {},
        {"outcome": "current", "notes": []},
        _available(outcome="ci_pending"),
        _available(outcome="ci_failed"),
        _available(outcome="error"),
        # Only internal changes: nothing the user would see.
        _available(notes=[]),
    ],
)
def test_nothing_is_told_without_a_version_that_brings_notes(state: dict[str, Any]) -> None:
    assert un.item(state, "zh-CN") is None


@pytest.mark.use_case(UC)
def test_closing_the_app_finishes_the_update_where_it_updates(home: Home) -> None:
    told = un.item(_available(how="restart_app"), "zh-CN")
    assert told is not None and "完全退出并重新打开 Claude app" in told["message"]
    english = un.item(_available(how="restart_app"), "en")
    assert english is not None and "reopen the Claude app" in english["message"]


@pytest.mark.use_case(UC)
def test_only_a_conclusive_check_replaces_what_was_found() -> None:
    now = "2026-12-05T03:00:00Z"
    kept = {**_available(checked_at="2026-12-04T00:00:00Z"), "told_n": 2}
    # Inconclusive or failed: the version found earlier stays, the interval does not move.
    pending = un.merge(kept, {"outcome": "ci_pending", "target": "c" * 40}, None, now)
    assert pending["outcome"] == "available" and pending["checked_at"] == "2026-12-04T00:00:00Z"
    assert pending["last_attempt"] == {"at": now, "outcome": "ci_pending", "target": "c" * 40}
    broken = un.merge(kept, None, "退出码 2", now)
    assert broken["last_attempt"] == {"at": now, "outcome": "error", "error": "退出码 2"}
    # Conclusive: replaced; what was told stays.
    current = un.merge(
        pending, {"outcome": "current", "checked_at": now, "notes": [], "extra": 1}, None, now
    )
    assert current["outcome"] == "current" and current["checked_at"] == now
    assert "last_attempt" not in current and "extra" not in current and "how" not in current
    assert current["told_n"] == 2


@pytest.mark.use_case(UC)
def test_a_version_installed_since_the_check_is_not_told() -> None:
    # Review r1 F1: the user updated (closing the app, a terminal update) after the check.
    assert un.item(_available(), "zh-CN", installed=3) is None
    partly = un.item(_available(), "zh-CN", installed=2)
    assert partly is not None and [n["n"] for n in partly["notes"]] == [3]
    assert "第 2 条" not in partly["message"]


@pytest.mark.use_case(UC)
def test_the_english_message_falls_back_and_marks_new_notes() -> None:
    # Review r1 F2: no date gives the commit; notes after the told ones are marked.
    state = {**_available(target_date=None), "told_n": 2}
    told = un.item(state, "en")
    assert told is not None
    assert told["message"].startswith(f"A new tsw version is available ({'b' * 12}):")
    assert "- (new) [New] note 3 (2026-12-05)" in told["message"]
    assert "- [Fixed] note 2" in told["message"]


@pytest.mark.use_case(UC)
def test_the_terminal_update_lists_what_it_brings() -> None:
    from tsw.host import self_update  # noqa: PLC0415  (command line only)

    base = {"to": "a" * 40, "actions": ["render"], "sequence": 5, "user_steps": ["重启"]}
    lines = self_update.summary({**base, "release_notes": [_note(1), _note(2, kind="fix")]})
    at = lines.index("这次更新带来（新的在前）：")
    assert lines[at + 1 : at + 3] == [
        "  - [修复] 第 2 条（2026-12-05）",
        "  - [新功能] 第 1 条（2026-12-05）",
    ]
    assert lines.index("接下来：") > at
    assert not any("这次更新带来" in line for line in self_update.summary(base))
    # The user's language (PR #137).
    english = self_update.summary({**base, "release_notes": [_note(1)]}, "en")
    assert "  - [New] note 1 (2026-12-05)" in english


@pytest.mark.use_case(UC)
def test_the_check_runs_the_checkout_in_a_child_process(home: Home) -> None:
    words = un.command(home, ["c" * 40, ""])
    assert words[1:3] == ["-m", "tsw"] and words[-1] == "--json"
    assert words[words.index("--home") + 1] == str(home.root)
    assert words[words.index("host") : words.index("host") + 2] == ["host", "update-check"]
    assert words.count("--running") == 1


# ---------------------------------------------------------------------- the preview (F-T391-1)


@pytest.mark.use_case(PLAN)
def test_the_rules_are_read_from_a_source_without_running_it() -> None:
    text = (REPO_ROOT / up.CLAUDE_CODE_RULES).read_text(encoding="utf-8")
    assert up.rules_in(text) == list(AUTO_MODE_RULES)
    changed = 'A = "x: " + "one"\nB = ("y: " "two")\nAUTO_MODE_RULES = (A, B)\n'
    assert up.rules_in(changed) == ["x: one", "y: two"]
    for unreadable in (
        None,
        "def (",
        "A = f'{1}'\nAUTO_MODE_RULES = (A,)\n",
        "AUTO_MODE_RULES = rules()\n",
        "AUTO_MODE_RULES = (MISSING,)\n",
    ):
        assert up.rules_in(unreadable) is None


@pytest.mark.use_case(PLAN)
def test_a_preview_counts_a_new_projection_version_as_to_do() -> None:
    categories = {"projection": [up.PROJECTION]}
    state = {"projection": "readable", "preview": True}
    planned = up.actions(categories, config=DEFAULTS, state=state, to="b" * 40)
    rebuild = next(a for a in planned if a["action"] == "ledger_rebuild")
    assert rebuild["pending"] is True
    assert up.terminal_advice(planned)["recommended"] is True
    # After the fast-forward the code that reads the projection is the new one: readable is done.
    planned = up.actions(categories, config=DEFAULTS, state={"projection": "readable"}, to="b" * 40)
    assert not next(a for a in planned if a["action"] == "ledger_rebuild")["pending"]


@pytest.mark.use_case(PLAN)
def test_the_release_notes_file_needs_no_action() -> None:
    assert up.classify(rn.PATH) == ["docs"]
