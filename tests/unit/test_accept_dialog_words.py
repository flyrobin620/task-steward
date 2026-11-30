"""The words the 验收对话框 sends the orchestrator and the checks on what the page sends
(DN006 §8.10, T376)."""

from __future__ import annotations

import pytest

from tsw.host import accept_dialog
from tsw.machine.ask_user import dashboard_accept, dashboard_task

ACCEPT = "UC-DIRECT-015"
LISTED = [
    {"follow_up_id": "F-T9-1", "title": "一"},
    {"follow_up_id": "F-T9-2", "title": "标" * 50},
    {"follow_up_id": "F-T9-3", "title": "三"},
    {"follow_up_id": "F-T9-10", "title": "十"},
]


@pytest.mark.use_case(ACCEPT)
def test_the_words_follow_the_list_and_keep_the_comments() -> None:
    picked = [
        {"follow_up_id": "F-T9-10", "decision": "defer", "comment": "下个月再看"},
        {"follow_up_id": "F-T9-2", "decision": "dismiss", "comment": ""},
        {"follow_up_id": "F-T9-1", "decision": "convert", "comment": "和 F-T9-3 合并"},
        {"follow_up_id": "F-T9-3", "decision": None, "comment": "问一下再说"},
    ]
    text = accept_dialog.words("T9", 2, 41, picked, LISTED)
    assert text.splitlines() == [
        "T9 已在 Dashboard 中验收（revision 2，账本序号 41）。follow-up：",
        "F-T9-1（一）转任务。备注：和 F-T9-3 合并",
        "F-T9-2（" + "标" * 39 + "…）驳回",
        "F-T9-3（三）备注：问一下再说",
        "F-T9-10（十）暂不处理。备注：下个月再看",
    ]
    some = accept_dialog.words("T9", 2, None, picked[2:3], LISTED)
    assert some.splitlines()[0] == "T9 已在 Dashboard 中验收（revision 2）。follow-up："
    assert some.splitlines()[-1] == "未选：F-T9-2、F-T9-3、F-T9-10"
    assert accept_dialog.summary(picked) == {"convert": 1, "dismiss": 1, "defer": 1}


@pytest.mark.use_case(ACCEPT)
def test_the_tag_names_the_task_and_the_submission() -> None:
    text = accept_dialog.tagged("T376", "acc-0123456789", "T376 已在 Dashboard 中验收。")
    assert text.startswith("[TaskSteward Dashboard 验收 T376 acc-0123456789]\n")
    assert dashboard_accept(text) == ("T376", "acc-0123456789")
    assert dashboard_task(text) is None
    assert dashboard_accept("  " + text) is None  # only at the start
    assert dashboard_accept("[TaskSteward Dashboard 验收 T376 short]\nx") is None


@pytest.mark.use_case(ACCEPT)
def test_what_the_page_sends_is_checked() -> None:
    seen, picked = accept_dialog.choices(
        {
            "follow_ups_seen": ["F-T9-1", "F-T9-2", "F-T9-1"],
            "follow_ups": [
                {"follow_up_id": "F-T9-1", "decision": "convert", "comment": "  合并\n到一起 "},
                {"follow_up_id": "F-T9-2", "decision": None, "comment": "   "},
            ],
        }
    )
    assert seen == ["F-T9-1", "F-T9-2"]
    # Whitespace is folded; an entry with neither a pick nor a comment is no pick.
    assert picked == [{"follow_up_id": "F-T9-1", "decision": "convert", "comment": "合并 到一起"}]
    for bad in (
        {"follow_ups_seen": "F-T9-1"},
        {"follow_ups_seen": ["F-T9-1"], "follow_ups": {"follow_up_id": "F-T9-1"}},
        {"follow_ups_seen": ["F-T9-1"], "follow_ups": [{"follow_up_id": "F-T9-2"}]},
        {
            "follow_ups_seen": ["F-T9-1"],
            "follow_ups": [{"follow_up_id": "F-T9-1", "decision": "x"}],
        },
        # Not a string: refused as invalid, not a TypeError (PR #107 review).
        {"follow_ups_seen": ["F-T9-1"], "follow_ups": [{"follow_up_id": "F-T9-1", "decision": []}]},
        {"follow_ups_seen": ["F-T9-1"], "follow_ups": [{"follow_up_id": "F-T9-1", "decision": {}}]},
        {"follow_ups_seen": ["F-T9-1"], "follow_ups": [{"follow_up_id": "F-T9-1", "comment": 3}]},
        {
            "follow_ups_seen": ["F-T9-1"],
            "follow_ups": [{"follow_up_id": "F-T9-1", "comment": "长" * 301}],
        },
        {
            "follow_ups_seen": ["F-T9-1"],
            "follow_ups": [
                {"follow_up_id": "F-T9-1", "decision": "convert"},
                {"follow_up_id": "F-T9-1", "decision": "dismiss"},
            ],
        },
    ):
        with pytest.raises(accept_dialog.Invalid):
            accept_dialog.choices(bad)
