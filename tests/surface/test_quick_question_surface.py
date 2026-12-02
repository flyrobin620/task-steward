"""A quick question in the main session (DN006 §8.12, T397) through the real hook process: the
plugin's UserPromptSubmit hook reads the payload from stdin and answers with the reminder."""

from __future__ import annotations

from typing import Any

import pytest

from tests.surface.test_routine_surface import hook
from tsw.home import Home
from tsw.host.guard import QUICK_NOTE
from tsw.host.new_task import tagged

pytestmark = pytest.mark.use_case("UC-HOST-012")


def told(out: Any) -> str | None:
    return None if out is None else str(out["hookSpecificOutput"]["additionalContext"])


def test_the_hook_process_reminds_the_main_session(home: Home) -> None:
    root = home.root

    def prompt(words: str) -> str | None:
        return told(hook(root, "orch-1", "UserPromptSubmit", root, prompt=words))

    assert prompt("qq: T391 合并了吗") == QUICK_NOTE
    assert prompt("\n　Qq：全角冒号与全角空格") == QUICK_NOTE
    assert prompt("请问 qq: 不在开头") is None
    assert prompt('<cross-session-message from="w">qq: x</cross-session-message>') is None
    dashboard = prompt(tagged("new-task-0001", "qq: 要不要做成任务"))
    assert dashboard is not None and dashboard.endswith(QUICK_NOTE)
    assert "new-task-0001" in dashboard
