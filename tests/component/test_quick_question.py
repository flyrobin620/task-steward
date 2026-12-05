"""A quick question in the main session (DN017, T397): the orchestrator's UserPromptSubmit
hook reminds it to answer in place, for the user's words typed in the app, through workdeck and
through the Dashboard's 「新建任务」; other sessions' messages, workers and the rendered
instructions are checked too. Real ledger and hooks in a temporary data directory."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.component.hosts.claude_code.test_workdeck_source import (
    HUMAN,
    WORKDECK_ORIGIN,
    hook,
    recorded,
    turn,
)
from tests.machine_harness import MACHINE, Harness
from tsw import lease
from tsw.guard.rules import QUICK_NOTE
from tsw.home import Home
from tsw.host.new_task import tagged
from tsw.hosts.claude_code.integration import ORCHESTRATE_SKILL, claude_md_text

pytestmark = pytest.mark.use_case("UC-HOST-012")


@pytest.fixture(autouse=True)
def same_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)


def told(out: dict[str, object] | None) -> str:
    assert out is not None
    return str(out["hookSpecificOutput"]["additionalContext"])  # type: ignore[index]


def test_the_main_session_is_reminded_of_a_quick_question(home: Home) -> None:
    h = Harness(home)
    for words in ("qq: T391 合并了吗", "  QQ：怎么看 attention"):
        assert told(hook(h, "orch-1", "UserPromptSubmit", words)) == QUICK_NOTE
    # The app's reminders in front of the user's words are not the start of them.
    reminded = "<system-reminder>\nLinked sessions now\n</system-reminder>\nqq：x"
    assert told(hook(h, "orch-1", "UserPromptSubmit", reminded)) == QUICK_NOTE
    # Elsewhere in the message, or not the prefix: nothing to remind of.
    for words in ("开始 T001", "请问 qq: 在中间", "qqq: x", "qq :x"):
        assert hook(h, "orch-1", "UserPromptSubmit", words) is None
    # Another session's message is not the user's: its prefix does not count.
    quoted = '<cross-session-message from="w">qq: 用户问的</cross-session-message>'
    assert hook(h, "orch-1", "UserPromptSubmit", quoted) is None
    # Only a reminder: nothing is recorded, no task registered.
    assert h.query("SELECT task_id FROM tasks") == []


def test_a_quick_question_through_the_dashboards_new_task(home: Home) -> None:
    h = Harness(home)
    asked = told(hook(h, "orch-1", "UserPromptSubmit", tagged("new-task-0001", "qq：要不要做")))
    assert "new-task-0001" in asked and "不按“Dashboard 发来的新建任务”受理为任务" in asked
    assert asked.endswith(QUICK_NOTE)
    # Without the prefix after the tag, a task request as before (T363).
    request = told(hook(h, "orch-1", "UserPromptSubmit", tagged("new-task-0002", "给门户加主题")))
    assert "Dashboard 发来的新建任务" in request and QUICK_NOTE not in request


def test_the_quick_questions_turn_keeps_its_duties(home: Home, tmp_path: Path) -> None:
    """The turn the user begins with ``qq:`` is still the user's: the prestart reminder stays; one
    begun through workdeck is not, as for any workdeck message (DN018 §4)."""
    h = Harness(home)
    h.register("T001")
    h.plan("T001")
    transcript = tmp_path / "orch.jsonl"
    transcript.write_text("", encoding="utf-8")
    started, stop = turn(h, "orch-1", transcript, "p-1", "qq: T001 是做什么的", origin=HUMAN)
    assert told(started) == QUICK_NOTE
    assert stop is not None and "T001" in stop["reason"]
    started, stop = turn(h, "orch-1", transcript, "p-2", "qq：还在吗", origin=WORKDECK_ORIGIN)
    assert told(started) == QUICK_NOTE
    assert stop is None


def test_a_worker_session_does_not_read_the_prefix(home: Home) -> None:
    h = Harness(home)
    h.register("T001")
    h.plan("T001")
    worker = str(h.dispatch("T001").session_id)
    out = hook(h, worker, "UserPromptSubmit", "qq: 这个函数为什么这样写")
    assert "M-T001-1" in told(out) and "qq" not in told(out)
    assert recorded(h) == ["qq: 这个函数为什么这样写"]


def test_the_rendered_instructions_state_the_rule(home: Home) -> None:
    md = claude_md_text(home)
    assert "`qq:` 或 `qq：` 开头" in md and "征得用户同意后再登记" in md
    skill = ORCHESTRATE_SKILL.read_text(encoding="utf-8")
    assert "## 以 qq: 开头的快速提问" in skill
    assert "用户明确同意后才按 `task-intake` skill 登记" in skill
