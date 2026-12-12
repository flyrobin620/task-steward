"""Unit tests for Dashboard low-bandwidth optimisations (DN022 §13, UC-DIRECT-002/004)."""

from __future__ import annotations

import gzip
import re
from typing import Any

import pytest

from tsw.events import Event
from tsw.host.flow import FlowTask, flow_payload
from tsw.host.status_app import (
    _accepts_gzip,
    _etag_matches,
    _EventCache,
    mask_token,
    unmask_token,
)
from tsw.host.status_assets import (
    APP_CSP,
    APP_SCRIPT_ASSET,
    APP_SCRIPT_HASH,
    ASSETS,
    CSP,
    CSS_ASSET,
    SCRIPT_ASSET,
    SCRIPT_HASH,
    asset,
)

mark = pytest.mark


def _event(
    seq: int,
    kind: str,
    task_id: str,
    rev: int,
    *,
    prev: str = "",
    checksum: str = "",
    **data: Any,
) -> Event:
    return Event(
        schema=1,
        sequence=seq,
        time=f"2026-12-12T00:00:{seq:02d}Z",
        type=kind,
        actor={"role": "cli"},
        prev=prev,
        checksum=checksum or f"chk-{seq}",
        task_id=task_id,
        revision=rev,
        data=data,
    )


class _FakeStorage:
    def __init__(self, events: list[Event]) -> None:
        self.events = events
        self.calls: list[int] = []

    def read(self, *, since: int = 0) -> list[Event]:
        self.calls.append(since)
        return [e for e in self.events if e.sequence > since]


@mark.use_case("UC-DIRECT-002")
def test_breach_xor_mask_roundtrip_uniqueness_and_validation() -> None:
    raw = "secret-token-abc-123"
    m1 = mask_token(raw)
    m2 = mask_token(raw)
    assert m1.startswith("m1.") and m2.startswith("m1.")
    assert m1 != m2
    assert raw not in m1 and raw not in m2
    assert unmask_token(m1) == raw
    assert unmask_token(m2) == raw
    # Unmasked tokens pass through for backwards compatibility.
    assert unmask_token(raw) == raw
    # Malformed masked tokens return empty string and never match.
    for bad in ("m1.", "m1.abc", "m1..", "m1.@@@.@@@", "m1.AA.AAAA", "m1.a.b.c"):
        assert unmask_token(bad) == "", bad


@mark.use_case("UC-DIRECT-002")
def test_accepts_gzip_and_etag_matching() -> None:
    assert _accepts_gzip("gzip, deflate, br")
    assert _accepts_gzip("br;q=1.0, gzip;q=0.5")
    assert _accepts_gzip("x-gzip")
    assert not _accepts_gzip(None)
    assert not _accepts_gzip("deflate, br")
    assert not _accepts_gzip("gzip;q=0, br;q=1")

    assert _etag_matches('"abc"', '"abc"')
    assert _etag_matches('W/"abc"', '"abc"')
    assert _etag_matches('"abc"', 'W/"abc"')
    assert _etag_matches('"x", W/"abc", "y"', 'W/"abc"')
    assert _etag_matches("*", '"abc"')
    assert not _etag_matches('"def"', '"abc"')
    assert not _etag_matches(None, '"abc"')


@mark.use_case("UC-DIRECT-002")
def test_fingerprinted_assets_precompressed_and_csp_boundaries() -> None:
    for item in (CSS_ASSET, SCRIPT_ASSET, APP_SCRIPT_ASSET):
        assert re.fullmatch(r"[a-z_]+\.[0-9a-f]{12}\.(css|js)", item.name), item.name
        assert asset(item.path) is item
        assert item.path in ASSETS
        assert item.gzip_body[:2] == b"\x1f\x8b"
        assert gzip.decompress(item.gzip_body) == item.body
        assert item.integrity.startswith("sha256-")
    assert SCRIPT_ASSET.integrity == SCRIPT_HASH
    assert APP_SCRIPT_ASSET.integrity == APP_SCRIPT_HASH
    assert asset("/assets/missing.js") is None
    # Pure hash-only script-src (no 'self'), style-src allows 'self' + 'unsafe-inline'.
    script_src = APP_CSP.split("script-src ")[1].split(";")[0]
    assert "'self'" not in script_src
    assert f"'{SCRIPT_HASH}'" in script_src and f"'{APP_SCRIPT_HASH}'" in script_src
    assert "style-src 'self' 'unsafe-inline'" in APP_CSP
    # Offline CSP stays unchanged.
    assert "'self'" not in CSP and "connect-src" not in CSP


@mark.use_case("UC-DIRECT-002")
def test_event_cache_hits_catches_up_incrementally_and_falls_back_on_rebuild() -> None:
    e1 = _event(1, "task.registered", "T001", 1, prev="", checksum="c1", goal="v1")
    e2 = _event(
        2,
        "task.requirement_changed",
        "T001",
        2,
        prev="c1",
        checksum="c2",
        revision=2,
        goal="v2",
        acceptance=["a"],
        user_source={"text": "改成 v2"},
    )
    storage = _FakeStorage([e1])
    cache = _EventCache()

    # Cold load: full read from 0.
    past, lines, chks = cache.sync(storage, 1, "c1")
    assert storage.calls == [0] and cache.full_reads == 1 and cache.hits == 0
    assert [r.goal for r in past["T001"]] == ["v1"]
    assert len(lines["T001"]) == 1 and chks == {1: "c1"}

    # Same (seq, checksum): cache hit, zero storage reads.
    cache.sync(storage, 1, "c1")
    assert storage.calls == [0] and cache.hits == 1

    # Normal append: incremental read(since=1).
    storage.events.append(e2)
    past, lines, chks = cache.sync(storage, 2, "c2")
    assert storage.calls == [0, 1] and cache.incremental_reads == 1
    assert [r.goal for r in past["T001"]] == ["v1", "v2"]
    assert len(lines["T001"]) == 2 and chks == {1: "c1", 2: "c2"}

    # Rebuild / diverged prev checksum: falls back to full read from 0.
    e3_diverged = _event(
        3, "task.registered", "T002", 1, prev="different", checksum="c3", goal="rebuilt"
    )
    storage.events = [
        _event(1, "task.registered", "T001", 1, prev="", checksum="new1", goal="new-v1"),
        _event(2, "task.note", "T001", 1, prev="new1", checksum="different"),
        e3_diverged,
    ]
    past, _, chks = cache.sync(storage, 3, "c3")
    assert storage.calls == [0, 1, 2, 0] and cache.full_reads == 2
    assert [r.goal for r in past["T001"]] == ["new-v1"]
    assert [r.goal for r in past["T002"]] == ["rebuilt"]
    assert chks[1] == "new1"


@mark.use_case("UC-DIRECT-002")
def test_event_cache_rebuild_failure_preserves_previous_snapshot() -> None:
    class _FailingStorage(_FakeStorage):
        fail_full = False

        def read(self, *, since: int = 0) -> list[Event]:
            if since == 0 and self.fail_full:
                raise OSError("disk read failed")
            return super().read(since=since)

    e1 = _event(1, "task.registered", "T001", 1, prev="", checksum="c1", goal="keep-me")
    storage = _FailingStorage([e1])
    cache = _EventCache()
    past, lines, chks = cache.sync(storage, 1, "c1")
    assert [r.goal for r in past["T001"]] == ["keep-me"] and len(lines["T001"]) == 1

    # Trigger full-read fallback (rollback/mismatch) that raises: old snapshot must stay intact.
    storage.fail_full = True
    with pytest.raises(OSError, match="disk read failed"):
        cache.sync(storage, 1, "different-checksum")
    past2, lines2, chks2 = cache.sync(storage, 1, "c1")
    assert [r.goal for r in past2["T001"]] == ["keep-me"]
    assert len(lines2["T001"]) == 1 and chks2 == chks


@mark.use_case("UC-DIRECT-004")
def test_flow_payload_computes_only_the_requested_combination() -> None:
    tasks = [
        FlowTask("T001", "arch ctx", "alpha", "code", "archived", 1, "2026-12-01T00:00:00Z", ""),
        FlowTask("T002", "arch alone", "beta", "code", "archived", 2, "2026-12-02T00:00:00Z", ""),
        FlowTask("T003", "live a", "alpha", "code", "in_progress", 3, "2026-12-03T00:00:00Z", ""),
        FlowTask("T004", "live b", "beta", "code", "in_progress", 4, "2026-12-04T00:00:00Z", ""),
    ]
    live = flow_payload(
        tasks,
        {"T003": ["T001"]},
        {},
        flags={"T003": "", "T004": ""},
        app=True,
        on_board=frozenset({"T003", "T004"}),
        repo_hue=lambda _: 212,
        references={"T003": ["T002", "T004"]},
        archived=False,
        fu=True,
        refs=False,
    )
    assert live["key"] == "live:dep,fu"
    assert len(live["layout"]["sets"]) == 1
    assert set(live["layout"]["ids"]) == {"T001", "T003", "T004"}
    assert 'data-id="T002"' not in live["nodes_html"]
    # Hover preview keeps peek ref routes and data-refs even when refs=0; wide stays omitted.
    assert 'data-refs="T002 T004"' in live["nodes_html"]
    peek = live["layout"]["sets"][0]["peek"]
    assert isinstance(peek, list) and any(row[0] == 2 for row in peek)
    assert live["layout"]["sets"][0]["wide"] == 0

    with_all = flow_payload(
        tasks,
        {"T003": ["T001"]},
        {},
        flags={"T003": "", "T004": ""},
        app=True,
        on_board=frozenset({"T003", "T004"}),
        repo_hue=lambda _: 212,
        references={"T003": ["T002", "T004"]},
        archived=True,
        fu=True,
        refs=True,
    )
    assert with_all["key"] == "all:dep,fu,ref"
    assert set(with_all["layout"]["ids"]) == {"T001", "T002", "T003", "T004"}
    assert 'data-refs="T002 T004"' in with_all["nodes_html"]
    wide = with_all["layout"]["sets"][0]["wide"]
    assert isinstance(wide, list) and any(row[0] == 2 for row in wide)
