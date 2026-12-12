"""The Dashboard page in a real browser, at a wide and a narrow window (DN022, T353).

The page is the ``views/STATUS.html`` tsw writes after each commit; Playwright drives the
system's Edge (channel ``msedge``, no browser download, T396) headless and opens a copy of the
page with ``tests/fixtures/dashboard_check.js`` added after the page's own script (the page's
Content-Security-Policy is kept, with the check's hash added to it). The check clicks, scrolls,
drags and measures in the page and writes what it saw into ``#check-result``, which the test
waits for and reads. The layout is the browser's own: nothing is simulated but the input events.
A browser that does not start, an error thrown in the page or a check that writes nothing fails
the test with what Playwright and the page reported.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser, Playwright, sync_playwright
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from tests.machine_harness import Harness
from tests.support import slack
from tsw.home import Home

mark = pytest.mark
# The browser has a time limit; with every core busy with the tier's other processes it was not
# met (T355), so the gate runs this file after them, on its own (docs/development/ci.md).
pytestmark = pytest.mark.alone

CHECK = Path(__file__).resolve().parents[1] / "fixtures" / "dashboard_check.js"
# The answer panel of the Dashboard app's page (DN025, T357).
ANSWER_CHECK = CHECK.with_name("answer_check.js")
# 「＋ 新建任务」 beside the title and the 「新建任务」 dialog (DN026, T363, T375).
NEW_TASK_CHECK = CHECK.with_name("new_task_check.js")
# The 验收对话框 (DN024, T376).
ACCEPT_CHECK = CHECK.with_name("accept_check.js")
UNSUPPORTED_CHECK = CHECK.with_name("unsupported_delivery_check.js")
# Windows runners (CI and the developers' machines) have Edge; Playwright finds it by its channel
# (not through ProgramFiles alone, which the test environment points at the test directory).
# ``TSW_TEST_BROWSER`` names another Chromium-based browser's executable instead.
CHANNEL = "msedge"
# CI values (seconds), scaled by slack(): starting the browser, and a check's run in the page.
START_SECONDS = 60
CHECK_SECONDS = 60
REPOS = ("alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta")
# A touch screen (T375): the browser reports a coarse pointer and no hover, as a phone or tablet
# does, so the page's (pointer:coarse) rules apply at any window size.
TOUCH = (
    "--blink-settings=primaryPointerType=2,availablePointerTypes=2,"
    "primaryHoverType=1,availableHoverTypes=1",
)
HINT = (
    "Edge 由 Playwright 启动（channel msedge，或 TSW_TEST_BROWSER 指定的浏览器）。"
    "没有安装 Edge 时安装它，或用 TSW_TEST_BROWSER 指定 Chrome 等 Chromium 浏览器；"
    "浏览器一启动就退出时，见 docs/development/test-environments.md 的“浏览器测试”。"
)

Launch = Callable[[tuple[str, ...]], Browser]

# The user's folders as they were before the test environment pointed them at the test directory
# (tests/conftest.py; read when this module is imported, before any test runs). Edge allows the
# debugging pipe Playwright drives it through only when the profile is not its default one, and on
# the CI runner it cannot tell its default without these (T396: "DevTools remote debugging requires
# a non-default data directory"). The browser's profile is still Playwright's temporary directory.
# Keyed as os.environ names them (upper case on Windows), so that they replace, not add to, the
# test's values when the two are merged.
FOLDERS = {
    key: value
    for key, value in os.environ.items()
    if key.upper() in ("HOME", "USERPROFILE", "LOCALAPPDATA", "PROGRAMFILES")
}


def start(playwright: Playwright, flags: tuple[str, ...]) -> Browser:
    """The system's Edge (or ``TSW_TEST_BROWSER``) headless, with ``flags`` added.

    The browser gets the test's environment as it is now (Playwright's driver would otherwise
    pass on the one it started with, before the test changed it), with the user's
    :data:`FOLDERS`.
    """
    chosen = os.environ.get("TSW_TEST_BROWSER") or None
    where = f"TSW_TEST_BROWSER={chosen}" if chosen else f"channel {CHANNEL}"
    try:
        return playwright.chromium.launch(
            executable_path=chosen,
            channel=None if chosen else CHANNEL,
            headless=True,
            args=list(flags),
            env={**os.environ, **FOLDERS},
            timeout=slack(START_SECONDS) * 1000,
        )
    except PlaywrightError as error:
        # Playwright's message has the browser's exit code and its output (``Browser logs``).
        message = error.message
    pytest.fail(f"浏览器没有启动（{where}）：{message}\n{HINT}", pytrace=False)


@pytest.fixture
def edge() -> Iterator[Launch]:
    """Start the browser for a set of launch flags, once each; all are closed after the test."""
    opened: dict[tuple[str, ...], Browser] = {}
    with sync_playwright() as playwright:

        def launch(flags: tuple[str, ...]) -> Browser:
            if flags not in opened:
                opened[flags] = start(playwright, flags)
            return opened[flags]

        yield launch
        for browser in opened.values():
            browser.close()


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
    edge: Launch,
    page: Path,
    tmp: Path,
    mode: str,
    size: tuple[int, int],
    *,
    check: Path = CHECK,
    flags: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Open ``page`` with ``check`` in a ``size`` window and return what the check wrote.

    Errors thrown in the page fail the test; so does a check that writes nothing in time, with
    the page's errors and console messages, which are what tells why.
    """
    target = tmp / f"page-{mode}-{check.stem}.html"
    target.write_text(with_check(page.read_text(encoding="utf-8"), check), encoding="utf-8")
    context = edge(flags).new_context(viewport={"width": size[0], "height": size[1]})
    errors: list[str] = []
    console: list[str] = []
    seconds = slack(CHECK_SECONDS)
    text: str | None = None
    problem = ""
    try:
        tab = context.new_page()
        tab.on("pageerror", lambda error: errors.append(f"{error.name}: {error.message}"))
        tab.on("console", lambda message: console.append(f"[{message.type}] {message.text}"))
        tab.goto(f"{target.as_uri()}?mode={mode}", timeout=seconds * 1000)
        tab.wait_for_selector("#check-result", state="attached", timeout=seconds * 1000)
        text = tab.text_content("#check-result")
    except PlaywrightTimeout:
        problem = f"在 {seconds:.0f} 秒内没有写出结果"
    except PlaywrightError as error:
        problem = f"运行失败：{error.message}\n{HINT}"
    finally:
        context.close()
    seen = f"\n页面错误：{errors or '无'}\n控制台（最后 20 条）：{console[-20:] or '无'}"
    if problem:
        pytest.fail(f"检查脚本 {check.name}（{mode}）{problem}{seen}", pytrace=False)
    assert not errors, f"页面抛出了错误（{check.name}，{mode}）：{seen}"
    assert text, f"{check.name}（{mode}）的结果是空的"
    return json.loads(text)


def look_app(
    edge: Launch,
    app: Any,
    page_html: str,
    mode: str,
    size: tuple[int, int],
    *,
    check: Path,
    flags: tuple[str, ...] = (),
    abort_paths: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Open an app-mode Dashboard page over a real ``make_server(app)`` HTTP/1.1 server so
    external ``/assets/*``, SRI + ``APP_CSP`` and ``/api/flow`` all run for real."""
    import threading  # noqa: PLC0415

    from tsw.host.status_app import COOKIE, make_server  # noqa: PLC0415

    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    injected = with_check(page_html, check)
    context = edge(flags).new_context(viewport={"width": size[0], "height": size[1]})
    errors: list[str] = []
    console: list[str] = []
    seconds = slack(CHECK_SECONDS)
    text: str | None = None
    problem = ""
    try:
        origin = f"http://127.0.0.1:{app.port}"
        context.add_cookies([{"name": f"{COOKIE}_{app.port}", "value": app.token, "url": origin}])
        tab = context.new_page()
        tab.on("pageerror", lambda error: errors.append(f"{error.name}: {error.message}"))
        tab.on("console", lambda message: console.append(f"[{message.type}] {message.text}"))
        tab.route(
            f"{origin}/?mode={mode}",
            lambda route: route.fulfill(
                status=200, content_type="text/html; charset=utf-8", body=injected
            ),
        )
        for pattern in abort_paths:
            tab.route(pattern, lambda route: route.abort())
        tab.goto(f"{origin}/?mode={mode}", timeout=seconds * 1000)
        tab.wait_for_selector("#check-result", state="attached", timeout=seconds * 1000)
        text = tab.text_content("#check-result")
    except PlaywrightTimeout:
        problem = f"在 {seconds:.0f} 秒内没有写出结果"
    except PlaywrightError as error:
        problem = f"运行失败：{error.message}\n{HINT}"
    finally:
        context.close()
        server.shutdown()
        server.server_close()
    seen = f"\n页面错误：{errors or '无'}\n控制台（最后 20 条）：{console[-20:] or '无'}"
    if problem:
        pytest.fail(f"检查脚本 {check.name}（{mode}）{problem}{seen}", pytrace=False)
    assert not errors, f"页面抛出了错误（{check.name}，{mode}）：{seen}"
    assert text, f"{check.name}（{mode}）的结果是空的"
    return json.loads(text)


def failed(result: dict[str, Any]) -> list[str]:
    return [f"{c['name']}: {c['detail']}" for c in result["checks"] if not c["ok"]]


@mark.use_case("UC-DIRECT-011")
def test_edge_starts_under_a_compatibility_layer(
    edge: Launch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process started with ``__COMPAT_LAYER`` (Windows' compatibility layer) passes it on to
    the browser. Edge then starts itself again without it and the first process exits at once
    with code 0 and no output (a headless ``--dump-dom`` gives nothing). It is why the browser
    tests failed in Claude sessions' shells (T390, T396); Playwright tells Edge not to do so.
    """
    monkeypatch.setenv("__COMPAT_LAYER", "RunAsInvoker")
    page = tmp_path / "plain.html"
    page.write_text('<!doctype html><p id="said">shown</p>', encoding="utf-8")
    tab = edge(()).new_page()
    tab.goto(page.as_uri(), timeout=slack(CHECK_SECONDS) * 1000)
    assert tab.text_content("#said") == "shown"


@mark.use_case("UC-DIRECT-011")
def test_the_page_in_a_browser_wide_and_narrow(h: Harness, edge: Launch, tmp_path: Path) -> None:
    page = board(h)
    wide = look(edge, page, tmp_path, "wide", (1400, 900))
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

    narrow = look(edge, page, tmp_path, "narrow", (390, 844))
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


def waiting(h: Harness) -> tuple[Any, str]:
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
    app = StatusApp(h.home, token="t" * 32)
    return app, app.page()


@mark.use_case("UC-DIRECT-013")
def test_the_answer_panel_in_a_browser_wide_and_narrow(h: Harness, edge: Launch) -> None:
    app, page = waiting(h)
    for mode, size in (("wide", (1400, 900)), ("narrow", (390, 844))):
        result = look_app(
            edge,
            app,
            page,
            mode,
            size,
            check=ANSWER_CHECK,
            abort_paths=("**/api/tasks/*/answer",),
        )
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
def test_the_new_task_dialog_in_a_browser_wide_and_narrow(h: Harness, edge: Launch) -> None:
    """「＋ 新建任务」 beside the title opens 「新建任务」 (T363, T375).

    The entry costs the header no height and is in view on a narrow screen; the dialog is
    centred and as tall as its content.
    """
    from tsw.host.status_app import StatusApp  # noqa: PLC0415

    h.register("T001", repo=REPOS[0], title="一个任务")
    h.register("T002", repo=REPOS[1], title="另一个任务")
    h.plan("T001")
    app = StatusApp(h.home, token="t" * 32)
    page = app.page()
    # 1024px: the header row is tightest there (T375 review); the entry must not wrap it. The
    # phone and the tablet are touch screens: their fields are 16px (iOS zooms into smaller ones).
    for mode, size, flags in (
        ("wide", (1400, 900), ()),
        ("mid", (1024, 900), ()),
        ("narrow", (390, 844), TOUCH),
        ("tablet", (1024, 900), TOUCH),
    ):
        result = look_app(
            edge,
            app,
            page,
            mode,
            size,
            check=NEW_TASK_CHECK,
            flags=flags,
            abort_paths=("**/api/spares", "**/api/tasks/new"),
        )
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
    h: Harness, edge: Launch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    for mode, size in (("wide", (1400, 900)), ("narrow", (390, 844))):
        result = look_app(edge, app, page, mode, size, check=ACCEPT_CHECK)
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
            "reload: closing the dialog reloads the page (before restarted)",
            "reload: closing the dialog reloads the page (before stale)",
            "stale: its reload button can be tapped",
        ):
            assert name in names, (mode, name)
        if mode == "narrow":
            assert "options: at least 44px tall on a narrow screen" in names
            # The narrow layout applies (a headless window may be a little wider than asked).
            assert result["sizes"]["narrow_dialog"]["vw"] <= 640, result["sizes"]


@mark.use_case("UC-DIRECT-015")
@mark.use_case("UC-DIRECT-013")
@mark.use_case("UC-HOST-015")
def test_unsupported_delivery_in_a_browser_hides_resend_and_offers_copy(
    edge: Launch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When delivery returns UNSUPPORTED on Copilot (e.g. github.exe missing), the accept dialog
    hides 重新发送 and offers 复制原话, the answer panel hides 刷新 and offers 复制原话, and
    the new-task dialog hides the spare pool when spares are not needed."""
    from tests.machine_harness import MACHINE  # noqa: PLC0415
    from tsw import lease  # noqa: PLC0415
    from tsw.home import init_home  # noqa: PLC0415
    from tsw.host.status_app import StatusApp  # noqa: PLC0415
    from tsw.hosts.copilot import session_inbox  # noqa: PLC0415
    from tsw.plugins import registry  # noqa: PLC0415

    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)
    monkeypatch.setenv(session_inbox.GITHUB_ENV, "off")
    home, _ = init_home(tmp_path / "copilot-browser", registry.host("copilot").text_slots())
    settings: dict[str, Any] = dict(registry.host("copilot").default_config())
    settings["plugins"] = {**settings["plugins"], "human_channels": ["in-session"]}
    h = Harness(home, settings)
    registry.host("copilot").render_instructions(home)
    worker = h.complete("T001")
    h.run("follow_up_record", worker, task_id="T001", items=[{"title": "跟进项", "detail": "说明"}])
    h.register("T002")
    h.plan("T002")
    asking = h.dispatch("T002")
    q_id = h.run("ask_user", asking, task_id="T002", question="选哪个？", options=["A", "B"])[
        "events"
    ][0]["data"]["request_id"]

    app = StatusApp(home, token="t" * 32)
    page = app.page()
    follow_ups = app.follow_ups("T001")
    _, accepted = app.accept_with(
        "T001",
        {
            "revision": 1,
            "command_id": "acc-unsup-b1",
            "follow_ups_seen": ["F-T001-1"],
            "follow_ups": [{"follow_up_id": "F-T001-1", "decision": "convert", "comment": ""}],
        },
    )
    _, answered = app.answer(
        "T002", {"request_id": q_id, "text": "A", "command_id": "ans-unsup-b1"}
    )
    _, new_resp = app.new_task({"text": "测试新建任务原话", "command_id": "new-unsup-b1"})
    spares = app.spares()
    replies = json.dumps(
        {
            "follow_ups": follow_ups,
            "accept": accepted,
            "answer": answered,
            "new_task": new_resp,
            "spares": spares,
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")
    page = page.replace(
        "</body>",
        f'<script type="application/json" id="check-replies">{replies}</script></body>',
        1,
    )
    result = look_app(edge, app, page, "wide", (1400, 900), check=UNSUPPORTED_CHECK)
    assert not failed(result), failed(result)
    names = {c["name"] for c in result["checks"]}
    for name in (
        "new-task: no spare count badge when spares not needed",
        "new-task: spare pool hidden when needed is false",
        "new-task: unsupported shows 复制原话 and Copilot wording",
        "new-task: unsupported links main session",
        "answer: unsupported offers 复制原话",
        "answer: unsupported hides 刷新",
        "answer: unsupported names Copilot app",
        "accept: unsupported hides 重新发送",
        "accept: unsupported offers 复制原话",
        "accept: unsupported names Copilot app and links main session",
    ):
        assert name in names, name


@mark.use_case("UC-DIRECT-002")
@mark.use_case("UC-DIRECT-004")
@mark.use_case("UC-DIRECT-014")
def test_dashboard_bandwidth_and_workdeck_prefix_in_a_real_browser(
    h: Harness, edge: Launch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real browser verification of DN022 §13: external fingerprinted assets with SRI under
    hash-only script-src, gzip + ETag/304, lazy #flow & card briefs, /api/board/search,
    zero /favicon.ico 404 on Markdown pages, and workdeck path-prefix + shim CSP compatibility."""
    import http.client  # noqa: PLC0415
    import threading  # noqa: PLC0415
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: PLC0415

    from tests.machine_harness import MACHINE  # noqa: PLC0415
    from tsw import lease  # noqa: PLC0415
    from tsw.host.status_app import COOKIE, StatusApp, make_server  # noqa: PLC0415

    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)
    h.register("T001", repo=REPOS[0], title="归档依赖任务", goal="已归档目标")
    h.register(
        "T002",
        repo=REPOS[0],
        title="活跃看板任务",
        goal="唯一任务书关键词 nebula_brief_458",
        acceptance=["首屏瘦身验收"],
    )
    h.plan("T002", ["T001"])
    h.run("task_cancel", task_id="T001", user_source=h.source("T001", 1, "cancel"))
    h.run("task_archive", task_id="T001", user_source=h.source("T001", 1, "archive"))
    h.run(
        "task_update",
        task_id="T002",
        goal="第二版任务书关键词 quasar_brief_458",
        acceptance=["后端全文搜索无回归"],
        user_source=h.source("T002", 1, "change", text="补充修订说明"),
    )
    h.register("T003", repo=REPOS[1], title="另一个无关归档任务")
    h.run("task_cancel", task_id="T003", user_source=h.source("T003", 1, "cancel"))
    h.run("task_archive", task_id="T003", user_source=h.source("T003", 1, "archive"))

    runs_dir = h.home.root / "runs" / "T002" / "a1"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "result.md").write_text("# 报告标题\n\n正文内容。\n", encoding="utf-8")

    app = StatusApp(h.home, token="tok-real-browser-458")
    server = make_server(app)
    wire_log: list[tuple[str, int]] = []
    handler_cls: Any = server.RequestHandlerClass
    orig_send_response = handler_cls.send_response

    def _logged_send_response(handler: Any, code: int, message: str | None = None) -> None:
        wire_log.append((str(handler.path), int(code)))
        orig_send_response(handler, code, message)

    monkeypatch.setattr(handler_cls, "send_response", _logged_send_response)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    # Tiny reverse proxy simulating workdeck's /d/<devbox>/plugins/tsw/ prefix + shim CSP append.
    prefix = "/d/devbox-1/plugins/tsw"
    shim_code = "window.__workdeckShimLoaded = true;"
    shim_hash = (
        "sha256-" + base64.b64encode(hashlib.sha256(shim_code.encode("utf-8")).digest()).decode()
    )

    class ProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            upstream_path = self.path[len(prefix) :] if self.path.startswith(prefix) else self.path
            upstream_path = upstream_path or "/"
            conn = http.client.HTTPConnection("127.0.0.1", app.port, timeout=15)
            fwd_headers = {
                "Host": f"127.0.0.1:{app.port}",
                "Cookie": self.headers.get("Cookie") or "",
                "Accept-Encoding": "identity",
            }
            if self.headers.get("If-None-Match"):
                fwd_headers["If-None-Match"] = self.headers["If-None-Match"]
            conn.request("GET", upstream_path, headers=fwd_headers)
            resp = conn.getresponse()
            raw = resp.read()
            ctype = resp.getheader("Content-Type") or ""
            if resp.status == 200 and ctype.startswith("text/html"):
                text = raw.decode("utf-8")
                text = text.replace(
                    "script-src &#x27;sha256-",
                    f"script-src &#x27;{shim_hash}&#x27; &#x27;sha256-",
                    1,
                )
                text = text.replace("<script ", f"<script>{shim_code}</script><script ", 1)
                raw = text.encode("utf-8")
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() in ("content-length", "content-encoding", "transfer-encoding"):
                    continue
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if raw:
                self.wfile.write(raw)
            conn.close()

    proxy = ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
    proxy_port = int(proxy.server_address[1])
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    proxy_thread.start()

    seconds = slack(CHECK_SECONDS)
    context = edge(()).new_context(viewport={"width": 1280, "height": 840})
    try:
        origin = f"http://127.0.0.1:{app.port}"
        tab = context.new_page()
        errors: list[str] = []
        csp_errors: list[str] = []
        responses: list[tuple[str, int, dict[str, str]]] = []
        tab.on("pageerror", lambda e: errors.append(f"{e.name}: {e.message}"))
        tab.on(
            "console",
            lambda m: (
                csp_errors.append(m.text)
                if "Content Security Policy" in m.text or m.type == "error"
                else None
            ),
        )
        tab.on("response", lambda r: responses.append((r.url, r.status, dict(r.headers))))

        # 1. Direct mode: sign in via ?token=..., load /, verify gzip + external SRI assets.
        tab.goto(f"{origin}/?token={app.token}", timeout=seconds * 1000)
        tab.wait_for_selector("#tools:not([hidden])", timeout=seconds * 1000)
        assert not errors and not csp_errors, (errors, csp_errors)
        asset_resps = [(u, s, hdrs) for u, s, hdrs in responses if "/assets/" in u]
        assert len(asset_resps) == 3 and all(s == 200 for _, s, _ in asset_resps), asset_resps
        assert all("immutable" in hdrs.get("cache-control", "") for _, _, hdrs in asset_resps)
        root_resps = [(u, s, hdrs) for u, s, hdrs in responses if u == f"{origin}/"]
        assert root_resps and root_resps[-1][1] == 200
        assert root_resps[-1][2].get("content-encoding") == "gzip"
        assert root_resps[-1][2].get("etag")

        # 2. Reload hits 304 on / and serves /assets/* from browser cache (no server hits).
        responses.clear()
        wire_log.clear()
        tab.reload(timeout=seconds * 1000)
        tab.wait_for_selector("#tools:not([hidden])", timeout=seconds * 1000)
        reload_root = [code for path, code in wire_log if path == "/"]
        assert reload_root == [304], wire_log
        assert not [path for path, _ in wire_log if path.startswith("/assets/")], wire_log

        # 3. Lazy #flow fetches /api/flow?archived=0 then archived=1.
        tab.click("#view-flow")
        tab.wait_for_selector('.fnode[data-id="T002"]', timeout=seconds * 1000)
        assert tab.locator('.fnode[data-id="T003"]').count() == 0
        tab.check("#flow-archived")
        tab.wait_for_selector('.fnode[data-id="T003"]', timeout=seconds * 1000)

        # 4. Lazy card brief fetches /api/tasks/T002/brief on first expand.
        tab.click("#view-status")
        tab.wait_for_selector(
            '#task-T002 details.brief[data-lazy-brief="T002"]', timeout=seconds * 1000
        )
        tab.click("#task-T002 details.brief:not(.history) summary")
        brief_ready = (
            "() => document.querySelector('#task-T002 details.brief:not(.history)')"
            ".textContent.includes('quasar_brief_458')"
        )
        tab.wait_for_function(brief_ready, timeout=seconds * 1000)
        assert "历史任务书（1）" in (
            tab.text_content("#task-T002 details.brief.history summary") or ""
        )

        # 5. Full-text search via /api/board/search finds earlier revision 'nebula_brief_458'.
        tab.fill("#q", "nebula_brief_458")
        tab.wait_for_function(
            "() => document.querySelectorAll('#board article.card').length === 1 "
            "&& !!document.querySelector('#board #task-T002')",
            timeout=seconds * 1000,
        )
        tab.fill("#q", "")

        # 6. Markdown full page triggers zero /favicon.ico 404.
        responses.clear()
        tab.goto(f"{origin}/runs/T002/a1/result.md", timeout=seconds * 1000)
        tab.wait_for_selector("h1", timeout=seconds * 1000)
        assert not [u for u, s, _ in responses if "favicon.ico" in u or s == 404], responses

        # 7. Workdeck prefix (/d/devbox-1/plugins/tsw/) + PluginProxy shim CSP compatibility.
        proxy_origin = f"http://127.0.0.1:{proxy_port}"
        context.add_cookies(
            [{"name": f"{COOKIE}_{app.port}", "value": app.token, "url": proxy_origin}]
        )
        errors.clear()
        csp_errors.clear()
        responses.clear()
        tab.goto(f"{proxy_origin}{prefix}/", timeout=seconds * 1000)
        tab.wait_for_selector("#tools:not([hidden])", timeout=seconds * 1000)
        assert tab.evaluate("() => window.__workdeckShimLoaded === true")
        assert not errors and not csp_errors, (errors, csp_errors)
        tab.click("#view-flow")
        tab.wait_for_selector('.fnode[data-id="T002"]', timeout=seconds * 1000)
        tab.click("#view-status")
        tab.click("#task-T002 details.brief:not(.history) summary")
        tab.wait_for_function(brief_ready, timeout=seconds * 1000)
        assert not errors and not csp_errors, (errors, csp_errors)
        assert all(f"{prefix}/" in u for u, _, _ in responses if u.startswith(proxy_origin)), [
            u for u, _, _ in responses if u.startswith(proxy_origin)
        ]
    finally:
        context.close()
        proxy.shutdown()
        proxy.server_close()
        server.shutdown()
        server.server_close()
