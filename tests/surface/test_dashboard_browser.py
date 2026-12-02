"""The Dashboard page in a real browser, at a wide and a narrow window (DN006 §8.10, T353).

The page is the ``views/STATUS.html`` tsw writes after each commit; a headless Edge or Chrome
opens a copy of it with ``tests/fixtures/dashboard_check.js`` added after the page's own script
(the page's Content-Security-Policy is kept, with the check's hash added to it). The check
clicks, scrolls, drags and measures in the page and writes what it saw into the page, which
the browser prints (``--dump-dom``). The layout is the browser's own: nothing is simulated
but the input events.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.machine_harness import Harness
from tests.support import slack
from tsw.home import Home

mark = pytest.mark
# The browser has a time limit; with every core busy with the tier's other processes it was not
# met (T355), so the gate runs this file after them, on its own (docs/development/ci.md).
pytestmark = pytest.mark.alone

CHECK = Path(__file__).resolve().parents[1] / "fixtures" / "dashboard_check.js"
# The answer panel of the Dashboard app's page (DN006 §8.10, T357).
ANSWER_CHECK = CHECK.with_name("answer_check.js")
# 「＋ 新建任务」 beside the title and the 「新建任务」 dialog (DN006 §8.10, T363, T375).
NEW_TASK_CHECK = CHECK.with_name("new_task_check.js")
# The 验收对话框 (DN006 §8.10, T376).
ACCEPT_CHECK = CHECK.with_name("accept_check.js")
# Windows runners (CI and the developers' machines) have Edge; Chrome or Chromium also work.
# The test environment points ProgramFiles at the test directory, so the folders are literal.
BROWSERS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)
REPOS = ("alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta")
# A touch screen (T375): the browser reports a coarse pointer and no hover, as a phone or tablet
# does, so the page's (pointer:coarse) rules apply at any window size.
TOUCH = (
    "--blink-settings=primaryPointerType=2,availablePointerTypes=2,"
    "primaryHoverType=1,availableHoverTypes=1",
)
NAMES = ("msedge", "microsoft-edge", "google-chrome", "chrome", "chromium", "chromium-browser")


def browser() -> str:
    """The browser to drive: ``TSW_TEST_BROWSER``, else Edge or Chrome where they install."""
    chosen = os.environ.get("TSW_TEST_BROWSER")
    if chosen:
        return chosen
    for candidate in BROWSERS:
        if Path(candidate).is_file():
            return candidate
    for name in NAMES:
        found = shutil.which(name)
        if found:
            return found
    pytest.fail("没有找到 Edge 或 Chrome：安装其一，或用 TSW_TEST_BROWSER 指定浏览器")


@pytest.fixture
def h(home: Home) -> Harness:
    repos = {name: {"path": f"~/src/{name}"} for name in REPOS}
    return Harness(home, {"repositories": repos})


def board(h: Harness) -> Path:
    """Eight repositories with a chain of dependencies each: wider and taller than a window."""
    lanes = len(REPOS)
    for n in range(1, 6 * lanes + 1):
        h.register(
            f"T{n:03d}", repo=REPOS[n % lanes], title=f"任务 {n} 的标题稍微长一些，用来占两行"
        )
    for n in range(1, 6 * lanes + 1):
        h.plan(f"T{n:03d}", [f"T{n - lanes:03d}"] if n > lanes else [])
    for n in (6 * lanes - 2, 6 * lanes - 1, 6 * lanes):
        h.run("task_cancel", task_id=f"T{n:03d}", user_source=h.source(f"T{n:03d}", 1, "cancel"))
    return h.home.root / "views" / "STATUS.html"


def with_check(page: str, check: Path = CHECK) -> str:
    """The page with the check after its own script, and the check's hash in its policy."""
    script = check.read_text(encoding="utf-8")
    assert "</" not in script
    digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode()
    policy = re.search(r"script-src ([^;]*);", html.unescape(page))
    assert policy, "the page has a script policy"
    page = page.replace(
        "script-src &#x27;sha256-", f"script-src &#x27;sha256-{digest}&#x27; &#x27;sha256-", 1
    )
    return page.replace("</body>", f"<script>{script}</script></body>", 1)


def look(
    page: Path,
    tmp: Path,
    mode: str,
    size: tuple[int, int],
    *,
    check: Path = CHECK,
    budget: int = 4000,
    flags: tuple[str, ...] = (),
) -> dict[str, Any]:
    target = tmp / f"page-{mode}-{check.stem}.html"
    target.write_text(with_check(page.read_text(encoding="utf-8"), check), encoding="utf-8")
    profile = tmp / f"browser-{mode}-{check.stem}"
    done = subprocess.run(
        [
            browser(),
            "--headless",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            f"--user-data-dir={profile}",
            f"--window-size={size[0]},{size[1]}",
            *flags,
            f"--virtual-time-budget={budget}",
            "--dump-dom",
            f"{target.as_uri()}?mode={mode}",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=slack(120),
        check=False,
    )
    found = re.search(r'<pre id="check-result">(.*?)</pre>', done.stdout, re.S)
    assert found, f"浏览器没有写出结果（退出码 {done.returncode}）：{done.stderr[-2000:]}"
    return json.loads(html.unescape(found.group(1)))


def failed(result: dict[str, Any]) -> list[str]:
    return [f"{c['name']}: {c['detail']}" for c in result["checks"] if not c["ok"]]


@mark.use_case("UC-DIRECT-011")
def test_the_page_in_a_browser_wide_and_narrow(h: Harness, tmp_path: Path) -> None:
    page = board(h)
    wide = look(page, tmp_path, "wide", (1400, 900))
    assert not failed(wide), failed(wide)
    names = {c["name"] for c in wide["checks"]}
    # The checks that matter ran (a check that stopped early leaves them out).
    for name in (
        "filters: nothing covers the panel",
        "filters: × drops a chip",
        "flow: legend folded",
        "flow: wheel down scrolls the page until the area reaches the top",
        "flow: the page ends with the area (no scrolling past it)",
        "flow: up at the area's top scrolls the page",
        "flow: mouse drag pans the view",
        "flow: the click ending a drag opens nothing",
        "flow: a press released outside does not pan later",
        "flow: with a chip above, the area still ends at the window's lower edge",
        "board: footer back",
    ):
        assert name in names, name
    assert wide["sizes"]["filters"] <= 60 and wide["sizes"]["flow_bar"] <= 40, wide["sizes"]

    narrow = look(page, tmp_path, "narrow", (390, 844))
    assert not failed(narrow), failed(narrow)
    names = {c["name"] for c in narrow["checks"]}
    for name in (
        "narrow: header is the title row",
        "narrow: 「⋯」 opens the ledger line and buttons",
        "narrow: every field is 16px",
        "narrow: the 16px search box keeps its height",
        "narrow: the panel is a bottom sheet",
        "flow: the area ends at the window's lower edge (its scrollbar in view)",
    ):
        assert name in names, name
    sizes = narrow["sizes"]
    assert sizes["header"] <= 44 and sizes["filters"] <= 60 and sizes["flow_bar"] <= 40, sizes


def waiting(h: Harness, tmp: Path) -> Path:
    """The Dashboard app's page with a task waiting on a question with options and an output."""
    from tsw.host.status_app import StatusApp  # noqa: PLC0415

    h.register("T001", repo=REPOS[0], title="等待回答的任务")
    h.register("T002", repo=REPOS[0], title="另一个任务")
    h.plan("T001")
    worker = h.dispatch("T001")
    h.run(
        "output_link",
        worker,
        task_id="T001",
        output_id="design",
        type="files",
        ref="work/T001/a1/design.html",
        role="设计草稿",
        evidence=["e"],
    )
    question = "调研结论见产出 design。\n方案 A：…\n方案 B：…\n选哪个？"
    h.run("ask_user", worker, task_id="T001", question=question, options=["方案 A", "方案 B"])
    page = tmp / "app.html"
    page.write_text(StatusApp(h.home, token="t" * 32).page(), encoding="utf-8")
    return page


@mark.use_case("UC-DIRECT-013")
def test_the_answer_panel_in_a_browser_wide_and_narrow(h: Harness, tmp_path: Path) -> None:
    page = waiting(h, tmp_path)
    for mode, size in (("wide", (1400, 900)), ("narrow", (390, 844))):
        result = look(page, tmp_path, mode, size, check=ANSWER_CHECK, budget=15000)
        assert not failed(result), (mode, failed(result))
        names = {c["name"] for c in result["checks"]}
        for name in (
            "panel: the options are buttons",
            *(("narrow: the answer field is 16px",) if mode == "narrow" else ()),
            "option: the confirmation shows the words",
            "send: a lost connection is an unknown result",
            "flow: the card opens the panel in a dialog",
            "flow: ✕ closes the dialog",
            "flow: the confirmation started on the board goes on in the dialog",
            "success: auto-refresh is no longer held",
        ):
            assert name in names, (mode, name)


@mark.use_case("UC-SPARE-004")
def test_the_new_task_dialog_in_a_browser_wide_and_narrow(h: Harness, tmp_path: Path) -> None:
    """「＋ 新建任务」 beside the title opens 「新建任务」 (T363, T375).

    The entry costs the header no height and is in view on a narrow screen; the dialog is
    centred and as tall as its content.
    """
    from tsw.host.status_app import StatusApp  # noqa: PLC0415

    h.register("T001", repo=REPOS[0], title="一个任务")
    h.register("T002", repo=REPOS[1], title="另一个任务")
    h.plan("T001")
    page = tmp_path / "app.html"
    page.write_text(StatusApp(h.home, token="t" * 32).page(), encoding="utf-8")
    # 1024px: the header row is tightest there (T375 review); the entry must not wrap it. The
    # phone and the tablet are touch screens: their fields are 16px (iOS zooms into smaller ones).
    for mode, size, flags in (
        ("wide", (1400, 900), ()),
        ("mid", (1024, 900), ()),
        ("narrow", (390, 844), TOUCH),
        ("tablet", (1024, 900), TOUCH),
    ):
        result = look(page, tmp_path, mode, size, check=NEW_TASK_CHECK, budget=8000, flags=flags)
        assert not failed(result), (mode, failed(result), result.get("sizes"))
        names = {c["name"] for c in result["checks"]}
        narrow_only = ("narrow: as tall as 「⋯」", "title: gives way when cut off")
        touch_only = (
            "touch: a coarse pointer",
            "touch: every field is 16px",
            "touch: the 16px search box keeps its height",
            "touch: the dialog's field is 16px",
        )
        for name in (
            "entry: beside the title in the header",
            "entry: amber at 0",
            "entry: readable at 0 and above",
            "header: the entry costs no height",
            *(("header: as tall as the title block",) if mode != "narrow" else ()),
            "dialog: the entry filters nothing",
            "entry: the count follows the pool",
            "layout: as tall as its content, not to the bottom",
            "send: a lost connection is an unknown result",
            *(narrow_only if mode == "narrow" else ()),
            *(touch_only if flags else ("desktop: fields keep the page's size",)),
        ):
            assert name in names, (mode, name)


@mark.use_case("UC-DIRECT-015")
def test_the_accept_dialog_in_a_browser_wide_and_narrow(
    h: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """「验收」 opens the 验收对话框: centred, as tall as its content, only the list scrolls
    (T376)."""
    from tests.machine_harness import MACHINE  # noqa: PLC0415
    from tsw import lease  # noqa: PLC0415
    from tsw.host.status_app import StatusApp  # noqa: PLC0415

    # The app writes on the machine that holds the lease (the harness's).
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)

    def done(task_id: str, title: str) -> Any:
        h.register(task_id, repo=REPOS[0], title=title)
        h.plan(task_id)
        worker = h.dispatch(task_id)
        h.finalize(worker, task_id)
        h.submit(worker, task_id)
        h.accept(task_id)
        return worker

    worker = done("T001", "有 follow-up 的任务")
    long = "\n".join(f"第 {n} 行说明：背景、做法与参考" for n in range(1, 7))
    items = [{"title": "多条合并为一个任务", "detail": long}]
    items += [{"title": f"第 {n} 条 follow-up", "detail": "一行说明"} for n in range(2, 13)]
    h.run("follow_up_record", worker, task_id="T001", items=items)
    done("T002", "没有 follow-up 的任务")
    third = done("T003", "备注很长的任务")
    h.run(
        "follow_up_record",
        third,
        task_id="T003",
        items=[{"title": f"第 {n} 条", "detail": "说明"} for n in range(1, 7)],
    )
    app = StatusApp(h.home, token="t" * 32)
    page = app.page()
    # The replies the check's fetch returns are the real app's (the page is opened from a file).
    picks = [
        {"follow_up_id": "F-T001-1", "decision": "convert", "comment": "和下一条合并成一个任务"},
        {"follow_up_id": "F-T001-2", "decision": "dismiss", "comment": ""},
        {"follow_up_id": "F-T001-3", "decision": None, "comment": "先问一下"},
    ]
    listed = {task: app.follow_ups(task) for task in ("T001", "T002")}
    seen = [f["follow_up_id"] for f in listed["T001"]["follow_ups"]]
    status, accepted = app.accept_with(
        "T001",
        {
            "revision": 1,
            "command_id": "acc-browser-01",
            "follow_ups_seen": seen,
            "follow_ups": picks,
        },
    )
    assert status == 200 and accepted["message"]["state"] in ("not_sent", "unknown"), accepted
    # T003 was accepted with long comments before the app restarted: the retry gets the words.
    listed["T003"] = app.follow_ups("T003")
    long_body = {
        "revision": 1,
        "command_id": "acc-browser-02",
        "follow_ups_seen": [f["follow_up_id"] for f in listed["T003"]["follow_ups"]],
        "follow_ups": [
            {"follow_up_id": f["follow_up_id"], "decision": "convert", "comment": "很长的备注" * 60}
            for f in listed["T003"]["follow_ups"]
        ],
    }
    assert app.accept_with("T003", long_body)[0] == 200
    status, restart = StatusApp(h.home, token="t" * 32).accept_with("T003", long_body)
    assert status == 409 and len(restart["words"]) > 1500, restart
    replies = json.dumps(
        {"list": listed, "accept": accepted, "restart": restart}, ensure_ascii=False
    )
    replies = replies.replace("</", "<\\/")
    page = page.replace(
        "</body>",
        f'<script type="application/json" id="check-replies">{replies}</script></body>',
        1,
    )
    target = tmp_path / "app.html"
    target.write_text(page, encoding="utf-8")
    for mode, size in (("wide", (1400, 900)), ("narrow", (390, 844))):
        result = look(target, tmp_path, mode, size, check=ACCEPT_CHECK, budget=10000)
        assert not failed(result), (mode, failed(result), result.get("sizes"))
        names = {c["name"] for c in result["checks"]}
        for name in (
            "plain: no follow-ups is the plain confirmation",
            "layout: not to the bottom",
            "scroll: only the list scrolls",
            "detail: 展开 shows it all, then 收起",
            "options: in one row",
            "options: a second click takes it back",
            "tap: the last item's option is reachable",
            "submit: the picks and comments",
            "result: the words not sent, with 重新发送",
            "resend: the same submission again",
            "resend: a lost answer is an unknown result",
            "resend: a lost body is an unknown result",
            "restart: 发给主会话 can be tapped",
            "stale: its reload button can be tapped",
        ):
            assert name in names, (mode, name)
        if mode == "narrow":
            assert "options: at least 44px tall on a narrow screen" in names
            # The narrow layout applies (a headless window may be a little wider than asked).
            assert result["sizes"]["narrow_dialog"]["vw"] <= 640, result["sizes"]
