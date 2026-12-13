"""Component tests for Dashboard HTTP/1.1, gzip, BREACH masking, caching, ETag/304 and P1a
on-demand endpoints on a real socket (DN022 §13, UC-DIRECT-002, UC-DIRECT-004, UC-DIRECT-012)."""

from __future__ import annotations

import gzip
import http.client
import json
import re
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from tests.machine_harness import Harness
from tests.support import slack
from tsw import lease
from tsw.home import Home
from tsw.host.status_app import COOKIE, StatusApp, make_server
from tsw.host.status_assets import APP_SCRIPT_ASSET, CSS_ASSET, SCRIPT_ASSET

mark = pytest.mark


@pytest.fixture
def h(home: Home, monkeypatch: pytest.MonkeyPatch) -> Harness:
    monkeypatch.setattr(lease, "this_machine", lambda: "m1")
    return Harness(home)


@pytest.fixture
def served(h: Harness) -> Iterator[StatusApp]:
    app = StatusApp(h.home, token="tok-bw-secret-123")
    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield app
    finally:
        server.shutdown()
        server.server_close()


def _request(
    app: StatusApp,
    method: str,
    path: str,
    *,
    cookie: bool = True,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes, int]:
    conn = http.client.HTTPConnection("127.0.0.1", app.port, timeout=slack(30))
    hdrs = {"Host": f"127.0.0.1:{app.port}", "Accept-Encoding": "identity"}
    if cookie:
        hdrs["Cookie"] = f"{COOKIE}_{app.port}={app.token}"
    if headers:
        hdrs.update(headers)
    conn.request(method, path, body=body, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read()
    out = (resp.status, {k.lower(): v for k, v in resp.getheaders()}, data, resp.version)
    conn.close()
    return out


@mark.use_case("UC-DIRECT-002")
def test_http11_keep_alive_and_connection_close_on_refused_post(
    h: Harness, served: StatusApp
) -> None:
    h.register("T001", title="keep alive check")
    conn = http.client.HTTPConnection("127.0.0.1", served.port, timeout=slack(30))
    hdrs = {
        "Host": f"127.0.0.1:{served.port}",
        "Cookie": f"{COOKIE}_{served.port}={served.token}",
        "Accept-Encoding": "identity",
    }
    try:
        conn.request("GET", "/api/version", headers=hdrs)
        r1 = conn.getresponse()
        b1 = r1.read()
        assert r1.version == 11 and r1.status == 200 and json.loads(b1)["ok"]
        sock1 = conn.sock
        # Second request reuses the exact same HTTP/1.1 TCP socket.
        conn.request("GET", "/api/spares", headers=hdrs)
        r2 = conn.getresponse()
        b2 = r2.read()
        assert r2.version == 11 and r2.status == 200 and json.loads(b2)["ok"]
        assert conn.sock is sock1
    finally:
        conn.close()

    # Refused POST with unread body sends Connection: close explicitly.
    status, headers, _, version = _request(
        served,
        "POST",
        "/api/tasks/T001/accept",
        headers={
            "Origin": "http://evil.example",
            "Content-Type": "application/json",
            "X-TSW-Token": served.token,
        },
        body=b'{"revision": 1}',
    )
    assert version == 11 and status == 403 and headers.get("connection", "").lower() == "close"

    status, headers, _, _ = _request(
        served,
        "POST",
        "/api/tasks/T001/accept",
        headers={
            "Origin": f"http://127.0.0.1:{served.port}",
            "Content-Type": "application/json",
            "X-TSW-Token": "m1.invalid.token",
        },
        body=b'{"revision": 1}',
    )
    assert status == 403 and headers.get("connection", "").lower() == "close"


@mark.use_case("UC-DIRECT-002")
def test_gzip_compression_and_breach_masked_token_write(h: Harness, served: StatusApp) -> None:
    h.complete("T001")
    s1, h1, b1, _ = _request(served, "GET", "/", headers={"Accept-Encoding": "gzip"})
    assert s1 == 200
    assert h1.get("content-encoding") == "gzip"
    assert "accept-encoding" in h1.get("vary", "").lower()
    assert b1[:2] == b"\x1f\x8b"
    html1 = gzip.decompress(b1).decode("utf-8")

    s2, h2, b2, _ = _request(served, "GET", "/", headers={"Accept-Encoding": "gzip"})
    assert s2 == 200 and h2.get("content-encoding") == "gzip"
    html2 = gzip.decompress(b2).decode("utf-8")

    t1 = re.search(r'<meta name="tsw-token" content="([^"]+)"', html1)
    t2 = re.search(r'<meta name="tsw-token" content="([^"]+)"', html2)
    assert t1 and t2
    tok1, tok2 = t1.group(1), t2.group(1)
    assert tok1.startswith("m1.") and tok2.startswith("m1.") and tok1 != tok2
    assert served.token not in html1 and served.token not in html2

    # Masked token from HTML is accepted by POST write endpoint.
    status, _, raw, _ = _request(
        served,
        "POST",
        "/api/tasks/T001/accept",
        headers={
            "Origin": f"http://127.0.0.1:{served.port}",
            "Content-Type": "application/json",
            "X-TSW-Token": tok1,
        },
        body=json.dumps({"revision": 1}).encode("utf-8"),
    )
    assert status == 200 and json.loads(raw)["ok"] is True


@mark.use_case("UC-DIRECT-012")
@mark.use_case("UC-DIRECT-002")
def test_external_assets_immutable_cache_and_pwa_304(served: StatusApp) -> None:
    for item in (CSS_ASSET, SCRIPT_ASSET, APP_SCRIPT_ASSET):
        status, headers, body, _ = _request(
            served, "GET", item.path, cookie=False, headers={"Accept-Encoding": "gzip"}
        )
        assert status == 200
        assert headers.get("content-encoding") == "gzip"
        assert headers.get("cache-control") == "public, max-age=31536000, immutable"
        assert headers.get("etag") == item.etag
        assert gzip.decompress(body) == item.body

        # Matching If-None-Match returns 304 with empty body and omits Content-Length
        # (RFC 9110 §8.6).
        s304, h304, b304, _ = _request(
            served,
            "GET",
            item.path,
            cookie=False,
            headers={"Accept-Encoding": "gzip", "If-None-Match": item.etag},
        )
        assert s304 == 304 and b304 == b"" and h304.get("etag") == item.etag
        assert "content-length" not in h304

    # PWA assets have max-age=86400 + ETag -> 304.
    for path in ("/icon.svg", "/manifest.webmanifest", "/icon-192.png"):
        status, headers, _, _ = _request(served, "GET", path, cookie=False)
        assert status == 200 and headers.get("cache-control") == "public, max-age=86400"
        etag = headers["etag"]
        s304, h304, b304, _ = _request(
            served, "GET", path, cookie=False, headers={"If-None-Match": etag}
        )
        assert s304 == 304 and b304 == b""
        assert "content-length" not in h304

    # A 304 on a persistent HTTP/1.1 socket keeps the same TCP socket usable for the next request.
    conn = http.client.HTTPConnection("127.0.0.1", served.port, timeout=5)
    try:
        conn.request("GET", CSS_ASSET.path, headers={"If-None-Match": CSS_ASSET.etag})
        r1 = conn.getresponse()
        assert r1.status == 304 and r1.read() == b""
        assert r1.getheader("Content-Length") is None
        assert (r1.getheader("Connection") or "").lower() != "close"
        sock1 = conn.sock
        assert sock1 is not None
        conn.request(
            "GET",
            "/api/version",
            headers={"Cookie": f"{COOKIE}_{served.port}={served.token}"},
        )
        r2 = conn.getresponse()
        assert r2.status == 200 and json.loads(r2.read())["ok"] is True
        assert conn.sock is sock1
    finally:
        conn.close()


@mark.use_case("UC-DIRECT-002")
@mark.use_case("UC-DIRECT-004")
def test_etags_304_version_poll_and_lazy_endpoints(h: Harness, served: StatusApp) -> None:
    h.register("T001", title="早期归档任务", goal="归档目标")
    h.register(
        "T002", title="主看板任务", goal="独一无二目标词 alpha_goal_xyz", acceptance=["验收词"]
    )
    h.plan("T002", ["T001"])
    h.run("task_cancel", task_id="T001", user_source=h.source("T001", 1, "cancel"))
    h.run("task_archive", task_id="T001", user_source=h.source("T001", 1, "archive"))
    h.run(
        "task_update",
        task_id="T002",
        goal="修订后目标 beta_goal_xyz",
        acceptance=["新验收词"],
        user_source=h.source("T002", 1, "change", text="用户原话 gamma_words_xyz"),
    )
    h.register("T003", title="无关归档任务")
    h.run("task_cancel", task_id="T003", user_source=h.source("T003", 1, "cancel"))
    h.run("task_archive", task_id="T003", user_source=h.source("T003", 1, "archive"))

    # GET / does not inline #flow or brief text, nor trigger full event scan.
    status, headers, body, _ = _request(served, "GET", "/")
    assert status == 200 and headers.get("cache-control") == "private, no-cache"
    board_etag = headers["etag"]
    board_html = body.decode("utf-8")
    assert 'data-flow-lazy="1"' in board_html and 'id="flow-layouts"' not in board_html
    assert 'data-lazy-brief="T002"' in board_html
    assert "beta_goal_xyz" not in board_html and "alpha_goal_xyz" not in board_html
    assert served._events.full_reads == 0  # pyright: ignore[reportPrivateUsage]

    # /api/version matches board ETag and 304 works on /.
    sv, _, bv, _ = _request(served, "GET", "/api/version")
    assert sv == 200 and json.loads(bv)["etag"] == board_etag
    s304, _, b304, _ = _request(served, "GET", "/", headers={"If-None-Match": board_etag})
    assert s304 == 304 and b304 == b""

    # /api/flow returns single live layout (T002 + context T001, not T003) and supports 304.
    sf, hf, bf, _ = _request(
        served, "GET", "/api/flow?archived=0&fu=1&refs=0", headers={"Accept-Encoding": "gzip"}
    )
    assert sf == 200 and hf.get("content-encoding") == "gzip"
    flow_data: dict[str, Any] = json.loads(gzip.decompress(bf))
    assert set(flow_data["layout"]["ids"]) == {"T001", "T002"}
    assert "T003" not in flow_data["nodes_html"]
    sf304, _, _, _ = _request(
        served,
        "GET",
        "/api/flow?archived=0&fu=1&refs=0",
        headers={"If-None-Match": hf["etag"]},
    )
    assert sf304 == 304

    sf_all, _, bf_all, _ = _request(served, "GET", "/api/flow?archived=1&fu=1&refs=0")
    assert sf_all == 200 and "T003" in json.loads(bf_all)["nodes_html"]

    # /api/tasks/T002/brief loads current brief + revision 1 history and supports 304.
    sb, hb, bb, _ = _request(served, "GET", "/api/tasks/T002/brief")
    assert sb == 200
    brief_data = json.loads(bb)
    assert "beta_goal_xyz" in brief_data["brief"]
    assert brief_data["history_count"] == 1 and "alpha_goal_xyz" in brief_data["history"]
    sb304, _, _, _ = _request(
        served, "GET", "/api/tasks/T002/brief", headers={"If-None-Match": hb["etag"]}
    )
    assert sb304 == 304
    assert _request(served, "GET", "/api/tasks/T999/brief")[0] == 404

    # /api/board/search finds matches inside current goal, earlier revision goal and user words.
    for term in ("beta_goal_xyz", "alpha_goal_xyz", "gamma_words_xyz"):
        ss, hs, bs, _ = _request(served, "GET", f"/api/board/search?q={term}")
        assert ss == 200 and json.loads(bs)["task_ids"] == ["T002"], term
        ss304, _, _, _ = _request(
            served,
            "GET",
            f"/api/board/search?q={term}",
            headers={"If-None-Match": hs["etag"]},
        )
        assert ss304 == 304

    # /tasks/T002 and /preferences also return ETag and 304.
    for path in ("/tasks/T002", "/preferences"):
        st, ht, _, _ = _request(served, "GET", path)
        assert st == 200 and ht.get("etag")
        s_hit, _, _, _ = _request(served, "GET", path, headers={"If-None-Match": ht["etag"]})
        assert s_hit == 304

    # New commit invalidates ETag and /api/version reports the new one.
    h.register("T004", title="新任务")
    sv2, _, bv2, _ = _request(served, "GET", "/api/version")
    assert sv2 == 200 and json.loads(bv2)["etag"] != board_etag
    s_new, _, _, _ = _request(served, "GET", "/", headers={"If-None-Match": board_etag})
    assert s_new == 200


@mark.use_case("UC-DIRECT-014")
@mark.use_case("UC-DIRECT-002")
def test_runs_and_work_file_caching_js_mime_downgrade_and_md_favicon(
    h: Harness, served: StatusApp
) -> None:
    h.register("T001")
    h.plan("T001")
    h.dispatch("T001")

    runs_dir = h.home.root / "runs" / "T001" / "a1"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "result.md").write_text(
        "# 报告\n\n![图](shot.png)\n" + ("正文 " * 200), encoding="utf-8"
    )
    (runs_dir / "payload.js").write_text("alert(1);\n", encoding="utf-8")

    # runs/ Markdown full page has favicon link, lazy image, max-age=300, ETag, gzip, 304.
    s_md, h_md, b_md, _ = _request(
        served, "GET", "/runs/T001/a1/result.md", headers={"Accept-Encoding": "gzip"}
    )
    assert s_md == 200
    assert h_md.get("cache-control") == "private, max-age=300"
    assert h_md.get("content-encoding") == "gzip"
    page = gzip.decompress(b_md).decode("utf-8")
    assert '<link rel="icon" href="data:,">' in page
    assert 'loading="lazy" decoding="async"' in page
    assert (
        _request(served, "GET", "/runs/T001/a1/result.md", headers={"If-None-Match": h_md["etag"]})[
            0
        ]
        == 304
    )

    # Non-asset JS files under runs/ are downgraded to text/plain with nosniff.
    s_js, h_js, _, _ = _request(served, "GET", "/runs/T001/a1/payload.js")
    assert s_js == 200
    assert h_js.get("content-type", "").startswith("text/plain")
    assert h_js.get("x-content-type-options") == "nosniff"

    # work/ page has private, no-cache + ETag -> 304.
    work_dir = h.home.root / "work" / "T001" / "a1"
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "draft.md").write_text("# 草稿\n", encoding="utf-8")
    s_w, h_w, _, _ = _request(served, "GET", "/work/T001/a1/draft.md")
    assert s_w == 200 and h_w.get("cache-control") == "private, no-cache" and h_w.get("etag")
    assert (
        _request(served, "GET", "/work/T001/a1/draft.md", headers={"If-None-Match": h_w["etag"]})[0]
        == 304
    )


@mark.use_case("UC-DIRECT-003")
def test_task_page_realigns_etag_and_timeline_when_commit_lands_before_ro_begin(
    h: Harness, served: StatusApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If a commit lands after ``ledger.view()`` releases ``COMMIT_LOCK`` and before the
    read-only SQLite ``BEGIN`` snapshot, ``task_page_response`` re-syncs its event cache and ETag
    to ``ro_tail`` so status, timeline and ETag stay consistent (DN022 §13.3)."""
    h.register("T001", title="快照一致性测试", goal="初版")
    # Warm the event cache on rev 1.
    found, _, etag1 = served.task_page_response("T001")
    assert found and etag1

    orig_sync = served._events.sync  # pyright: ignore[reportPrivateUsage]
    injected = {"done": False}

    def _sync_with_racing_commit(storage: Any, seq: int, checksum: str) -> Any:
        out = orig_sync(storage, seq, checksum)
        if not injected["done"]:
            injected["done"] = True
            h.run(
                "task_update",
                task_id="T001",
                goal="并发提交后的第二版",
                acceptance=["一致性"],
                user_source=h.source("T001", 1, "change", text="并发改动"),
            )
        return out

    monkeypatch.setattr(served._events, "sync", _sync_with_racing_commit)  # pyright: ignore[reportPrivateUsage]
    found2, page2, etag2 = served.task_page_response("T001")
    assert found2 and page2 is not None
    assert etag2 != etag1
    assert "并发提交后的第二版" in page2
    assert "task.requirement_changed" in page2
    # Subsequent request with etag2 hits 304 cleanly.
    found3, page3, etag3 = served.task_page_response("T001", if_none_match=etag2)
    assert found3 and page3 is None and etag3 == etag2


@mark.use_case("UC-DIRECT-002")
@mark.use_case("UC-DIRECT-014")
def test_file_etag_normalises_view_param_preventing_header_injection(
    h: Harness, served: StatusApp
) -> None:
    runs_dir = h.home.root / "runs" / "T001" / "a1"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "result.md").write_text("# 安全检查\n", encoding="utf-8")
    status, headers, _, _ = _request(
        served, "GET", "/runs/T001/a1/result.md?view=page%0D%0AX-Injected%3A%20yes"
    )
    assert status == 200
    assert "x-injected" not in headers
    assert headers["etag"].endswith('-page"')
    assert "\r" not in headers["etag"] and "\n" not in headers["etag"]


@mark.use_case("UC-DIRECT-002")
@mark.use_case("UC-DIRECT-003")
def test_token_pages_vary_on_cookie_and_never_304_across_different_tokens(
    h: Harness,
) -> None:
    h.register("T001", title="多浏览器令牌测试")
    valid = {"tok-browser-a", "tok-browser-b"}
    app = StatusApp(h.home, verify=lambda t: t in valid)
    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for path in ("/", "/tasks/T001", "/preferences"):
            s_a, h_a, _, _ = _request(
                app,
                "GET",
                path,
                cookie=False,
                headers={"Cookie": f"{COOKIE}_{app.port}=tok-browser-a"},
            )
            assert s_a == 200
            assert "cookie" in h_a.get("vary", "").lower()
            etag_a = h_a["etag"]

            # Same token hits 304 and still carries Vary: Accept-Encoding, Cookie.
            s_304, h_304, _, _ = _request(
                app,
                "GET",
                path,
                cookie=False,
                headers={
                    "Cookie": f"{COOKIE}_{app.port}=tok-browser-a",
                    "If-None-Match": etag_a,
                },
            )
            assert s_304 == 304 and "cookie" in h_304.get("vary", "").lower()

            # Different browser token with old If-None-Match gets 200 (never stale 304).
            s_b, h_b, _, _ = _request(
                app,
                "GET",
                path,
                cookie=False,
                headers={
                    "Cookie": f"{COOKIE}_{app.port}=tok-browser-b",
                    "If-None-Match": etag_a,
                },
            )
            assert s_b == 200 and h_b["etag"] != etag_a
    finally:
        server.shutdown()
        server.server_close()


@mark.use_case("UC-DIRECT-002")
def test_board_search_covers_outputs_in_more_and_cross_field_multi_word_queries(
    h: Harness, served: StatusApp
) -> None:
    from urllib.parse import quote  # noqa: PLC0415

    from tsw.tasks import STATUS_LABELS  # noqa: PLC0415

    h.register("T001", title="搜索测试", goal="包含任务书词 brief_token_99")
    h.plan("T001")
    worker = h.dispatch("T001")
    h.run(
        "output_link",
        worker,
        task_id="T001",
        output_id="O-T001-design",
        type="dataset",
        ref="runs/T001/a1/metrics_xyz.csv",
        role="基准数据",
        evidence=["e"],
    )
    status_label = STATUS_LABELS["in_progress"]
    # Query spanning card-face status label, brief text and lazy-more output name/role.
    for query in (
        "metrics_xyz.csv",
        "基准数据",
        f"{status_label} brief_token_99",
        "O-T001-design brief_token_99",
    ):
        status, _, body, _ = _request(served, "GET", f"/api/board/search?q={quote(query)}")
        assert status == 200 and json.loads(body)["task_ids"] == ["T001"], query
