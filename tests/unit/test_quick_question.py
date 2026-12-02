"""Which words of the user's are a quick question to the main session (DN006 §8.12, T397)."""

from __future__ import annotations

import pytest

from tsw.host.new_task import tagged
from tsw.machine.ask_user import dashboard_task_words, quick_question, user_words

pytestmark = pytest.mark.use_case("UC-HOST-012")


@pytest.mark.parametrize(
    "words",
    [
        "qq: T391 合并了吗",
        "qq：T391 合并了吗",  # full-width colon
        "QQ: upper case",
        "Qq：mixed case",
        "qq:",
        "   qq: leading spaces",
        "\n\tqq: a newline and a tab first",
        "　qq：a full-width space first",
    ],
)
def test_a_quick_question(words: str) -> None:
    assert quick_question(words)


@pytest.mark.parametrize(
    "words",
    [
        "请问 qq: 不在开头",
        "T391 的进度？qq：",
        "qqq: three letters",
        "aqq: a letter before",
        "qq :a space before the colon",
        "qq　：a full-width space before the colon",
        "q q: split",
        "qq 号是多少",
        "qq",
        "ｑｑ：full-width letters",
        "",
    ],
)
def test_not_a_quick_question(words: str) -> None:
    assert not quick_question(words)


def test_the_host_reminders_in_front_do_not_hide_the_prefix() -> None:
    prompt = "<system-reminder>linked sessions</system-reminder>\n\nqq：怎么回事"
    assert quick_question(user_words(prompt))


def test_the_words_after_a_dashboard_task_tag() -> None:
    text = tagged("new-task-0001", "qq: 这个要不要做成任务")
    assert dashboard_task_words(text) == "qq: 这个要不要做成任务"
    assert quick_question(dashboard_task_words(text) or "")
    assert not quick_question(text)  # the tag comes first
    assert dashboard_task_words("qq: 没有标记") is None
