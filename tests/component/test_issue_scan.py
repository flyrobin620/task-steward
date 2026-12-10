"""Component tests for GitHub issue scanning, optimistic-lock claiming, disposition and brief
injection (DN050, UC-ROUTINE-004).

``gh`` is replaced by a stateful Python stand-in on ``PATH`` (simulated GitHub API); the ledger,
projection, routine cache, MCP server and brief rendering are all real.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.machine_harness import MACHINE, ORCH, Harness
from tsw import lease
from tsw.errors import TswError
from tsw.home import Home
from tsw.host import inbox as inbox_mod
from tsw.host.identity import SESSION_ENV
from tsw.host.mcp import Server
from tsw.machine import routine as routine_mod

UC = "UC-ROUTINE-004"

FAKE_GH_SCRIPT = r"""
import json, os, sys
from pathlib import Path

state_path = Path(os.environ["FAKE_GH_STATE"])
state = json.loads(state_path.read_text(encoding="utf-8"))
args = sys.argv[1:]

# Record call for assertions.
state.setdefault("calls", []).append({
    "args": args,
    "gh_token": os.environ.get("GH_TOKEN"),
    "github_token": os.environ.get("GITHUB_TOKEN"),
    "ghes_token": os.environ.get("GH_ENTERPRISE_TOKEN"),
})

def save():
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

# gh auth token --hostname <h> --user <u>
if args[:2] == ["auth", "token"]:
    user = args[args.index("--user") + 1] if "--user" in args else ""
    tokens = state.get("tokens", {})
    save()
    if user in tokens:
        sys.stdout.write(tokens[user] + "\n")
        sys.exit(0)
    sys.stderr.write(f"no token for {user}\n")
    sys.exit(1)

if args[:1] != ["api"]:
    save()
    sys.stderr.write(f"unexpected args: {args}\n")
    sys.exit(1)

method = "GET"
if "--method" in args:
    method = args[args.index("--method") + 1]
fields = {}
endpoint = ""
i = 1
while i < len(args):
    tok = args[i]
    if tok in ("--hostname", "--method", "--jq", "--input"):
        i += 2
        continue
    if tok in ("-f", "-F"):
        k, _, v = args[i + 1].partition("=")
        fields[k] = v
        i += 2
        continue
    if not tok.startswith("-") and not endpoint:
        endpoint = tok
    i += 1

if endpoint == "user":
    save()
    sys.stdout.write(state.get("login", "tester") + "\n")
    sys.exit(0)

if state.get("fail_next"):
    err = state["fail_next"]
    if isinstance(err, list):
        msg = err.pop(0) if err else None
    else:
        msg = err
    if msg:
        save()
        sys.stderr.write(str(msg) + "\n")
        sys.exit(1)

# GET repos/o/r/issues
if method == "GET" and endpoint.endswith("/issues"):
    save()
    page = int(fields.get("page", "1"))
    pages = state.get("pages")
    if pages is not None:
        items = pages[page - 1] if page - 1 < len(pages) else []
    else:
        items = state.get("issues", []) if page == 1 else []
    sys.stdout.write(json.dumps(items, ensure_ascii=False))
    sys.exit(0)

# GET repos/o/r/issues/<n>
if method == "GET" and "/issues/" in endpoint and not endpoint.endswith("/comments"):
    num = int(endpoint.rsplit("/", 1)[1])
    found = next((i for i in state.get("issues", []) if i.get("number") == num), None)
    save()
    if found is None:
        sys.stderr.write("404 Not Found\n")
        sys.exit(1)
    sys.stdout.write(json.dumps(found, ensure_ascii=False))
    sys.exit(0)

# GET repos/o/r/issues/<n>/comments
if method == "GET" and endpoint.endswith("/comments"):
    num = str(endpoint.split("/issues/")[1].split("/")[0])
    page = int(fields.get("page", "1"))
    if state.pop("fail_comments_once", False):
        save()
        sys.stderr.write("temporary readback error\n")
        sys.exit(1)
    if state.get("full_comment_pages"):
        comments = [{"id": page * 1000 + idx, "body": "plain"} for idx in range(100)]
    else:
        comments = state.get("comments", {}).get(num, []) if page == 1 else []
    save()
    sys.stdout.write(json.dumps(comments, ensure_ascii=False))
    sys.exit(0)

# POST repos/o/r/issues/<n>/comments
if method == "POST" and "/comments" in endpoint:
    num = str(endpoint.split("/issues/")[1].split("/")[0])
    payload = json.loads(sys.stdin.read())
    if state.pop("fail_reread_after_post", False):
        state["fail_comments_once"] = True
    # Optional simulated concurrent race: inject rival comment with lower ID right before ours.
    rival = state.pop("inject_race_comment", None)
    comments = state.setdefault("comments", {}).setdefault(num, [])
    if rival is not None:
        comments.append(rival)
    next_id = max((int(c["id"]) for c in comments), default=100) + 1
    if state.get("force_post_id"):
        next_id = int(state.pop("force_post_id"))
    created = {
        "id": next_id,
        "html_url": f"https://github.com/example-org/example-app/issues/{num}#issuecomment-{next_id}",
        "user": {"login": state.get("login", "tester")},
        "created_at": "2026-12-10T08:01:00Z",
        "body": payload["body"],
    }
    comments.append(created)
    save()
    sys.stdout.write(json.dumps(created, ensure_ascii=False))
    sys.exit(0)

# DELETE repos/o/r/issues/comments/<id>
if method == "DELETE" and "/issues/comments/" in endpoint:
    cid = int(endpoint.rsplit("/", 1)[1])
    if state.get("fail_delete"):
        save()
        sys.stderr.write("403 Forbidden\n")
        sys.exit(1)
    for num, comments in state.get("comments", {}).items():
        state["comments"][num] = [c for c in comments if int(c["id"]) != cid]
    save()
    sys.exit(0)

# PATCH repos/o/r/issues/comments/<id>
if method == "PATCH" and "/issues/comments/" in endpoint:
    cid = int(endpoint.rsplit("/", 1)[1])
    payload = json.loads(sys.stdin.read())
    for comments in state.get("comments", {}).values():
        for c in comments:
            if int(c["id"]) == cid:
                c["body"] = payload["body"]
    save()
    sys.stdout.write(json.dumps({"id": cid}))
    sys.exit(0)

save()
sys.stderr.write(f"unhandled {method} {endpoint}\n")
sys.exit(1)
"""


class FakeGhApi:
    """Stateful ``gh`` stand-in on ``PATH`` for component tests."""

    def __init__(self, tmp_path: Path, initial: dict[str, Any]) -> None:
        self.dir = tmp_path / "fake-bin"
        self.dir.mkdir(exist_ok=True)
        self.state_path = tmp_path / "fake-gh-state.json"
        self.set_state(initial)
        script = self.dir / "fake_gh.py"
        script.write_text(FAKE_GH_SCRIPT, encoding="utf-8")
        if os.name == "nt":
            shim = self.dir / "gh.cmd"
            shim.write_text(f'@"{sys.executable}" -X utf8 "{script}" %*\n', encoding="utf-8")
        else:
            shim = self.dir / "gh"
            shim.write_text(
                f'#!/bin/sh\nexec "{sys.executable}" -X utf8 "{script}" "$@"\n', encoding="utf-8"
            )
            shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def set_state(self, state: dict[str, Any]) -> None:
        self.state_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def read_state(self) -> dict[str, Any]:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def env(self, session_id: str) -> dict[str, str]:
        out = {
            **os.environ,
            "PATH": str(self.dir) + os.pathsep + os.environ.get("PATH", ""),
            "FAKE_GH_STATE": str(self.state_path),
            SESSION_ENV: session_id,
        }
        for key in (
            "GH_TOKEN",
            "GITHUB_TOKEN",
            "GH_ENTERPRISE_TOKEN",
            "GITHUB_ENTERPRISE_TOKEN",
            "COPILOT_AGENT_SESSION_ID",
        ):
            out.pop(key, None)
        return out


@pytest.fixture(autouse=True)
def same_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)


def _start_routine(h: Harness, env: dict[str, str]) -> Server:
    out = h.run("routine_start", user_turn=True)
    generation = out["events"][0]["data"]["generation"]
    h.run("routine_bind", generation=generation, session_id="routine-1")
    h.run("routine_detached", generation=generation)
    return Server(h.home, env, h.home.root / "routine")


def _issue_92(state: str = "open") -> dict[str, Any]:
    return {
        "number": 92,
        "state": state,
        "title": 'Default select "只看运行中" in one machine view.',
        "user": {"login": "alice"},
        "created_at": "2026-12-10T07:17:00Z",
        "html_url": "https://github.com/example-org/example-app/issues/92",
        "labels": [],
        "comments": 0,
        "body": "Please default select running only.",
    }


def _repo_config(
    *, since: str | None = "2026-12-10T00:00:00Z", auth_profile: str | None = "gh-work"
) -> dict[str, Any]:
    issues_cfg: dict[str, Any] = {"watch": True, "every_minutes": 60}
    if since is not None:
        issues_cfg["since"] = since
    repo: dict[str, Any] = {
        "provider": "github",
        "host": "github.com",
        "repository": "example-org/example-app",
        "aliases": ["app"],
        "issues": issues_cfg,
    }
    if auth_profile is not None:
        repo["auth_profile"] = auth_profile
    return {
        "accounts": {
            "gh-work": {
                "provider": "github",
                "host": "github.com",
                "account": "work-bot",
                "auth": {"kind": "gh"},
            }
        },
        "repositories": {"example-app": repo},
    }


@pytest.mark.use_case(UC)
def test_baseline_without_since_skips_backlog_then_forwards_new(home: Home, tmp_path: Path) -> None:
    fake = FakeGhApi(
        tmp_path,
        {
            "tokens": {"work-bot": "tok-secret"},
            "issues": [_issue_92()],
            "comments": {},
        },
    )
    h = Harness(home, _repo_config(since=None))
    routine_srv = _start_routine(h, fake.env("routine-1"))

    board = routine_srv.call("routine_board", {})
    (row,) = [j for j in board["jobs"] if j["job_id"] == "issue-scan"]
    assert row["run"] == {"job_id": "issue-scan", "repo": "example-app"}
    assert "fetch" not in row

    # First run without since establishes baseline; old issue #92 is NOT forwarded.
    first = routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    assert [e["type"] for e in first["events"]] == ["routine.issue_baseline"]
    assert first["forward"]["send"] is False

    # Verify token went into GH_TOKEN for the auth_profile account.
    calls = fake.read_state()["calls"]
    api_calls = [c for c in calls if c["args"][:1] == ["api"]]
    assert api_calls and api_calls[0]["gh_token"] == "tok-secret"

    # A brand new issue created well after baseline IS discovered and forwarded.
    st = fake.read_state()
    st["issues"].append(
        {
            **_issue_92(),
            "number": 93,
            "title": "New after baseline",
            "created_at": "2099-01-01T00:00:00Z",
        }
    )
    fake.set_state(st)
    second = routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    assert [e["type"] for e in second["events"]] == ["routine.issue_seen"]
    assert second["events"][0]["data"]["number"] == 93
    assert second["forward"]["send"] is True
    assert "#93 New after baseline" in second["forward"]["message"]


@pytest.mark.use_case(UC)
def test_scan_discovers_deduplicates_and_handles_fetch_failures(home: Home, tmp_path: Path) -> None:
    fake = FakeGhApi(
        tmp_path,
        {
            "tokens": {"work-bot": "tok-1"},
            "issues": [_issue_92()],
            "comments": {},
        },
    )
    h = Harness(home, _repo_config(since="2026-12-10T00:00:00Z"))
    routine_srv = _start_routine(h, fake.env("routine-1"))

    # First scan discovers #92.
    res1 = routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    assert [e["type"] for e in res1["events"]] == ["routine.issue_seen"]
    assert res1["forward"]["send"] is True
    assert res1["forward"]["session_id"] == ORCH.session_id
    assert "#92" in res1["forward"]["message"]

    # Second scan deduplicates: zero events, no wake.
    res2 = routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    assert res2["events"] == []
    assert res2["forward"]["send"] is False

    # Consecutive fetch failures: 1 & 2 silent, 3rd alerts once + attention lists fetch_failing.
    st = fake.read_state()
    st["fail_next"] = ["rate limit 1", "rate limit 2", "rate limit 3", "rate limit 4"]
    fake.set_state(st)

    f1 = routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    f2 = routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    assert f1["forward"]["send"] is False
    assert f2["forward"]["send"] is False

    f3 = routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    assert f3["forward"]["send"] is True
    assert "连续 3 次失败" in f3["forward"]["message"]
    assert "rate limit 3" in f3["forward"]["message"]

    with h.ledger.view() as conn:
        att = inbox_mod.attention(conn, h.ledger.storage, h.config, routine_mod.load_cache(home))
    failing = [r for r in att["routine"] if r.get("state") == "fetch_failing"]
    assert len(failing) == 1 and failing[0]["repo"] == "example-app" and failing[0]["count"] == 3

    # 4th failure does not re-alert.
    f4 = routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    assert f4["forward"]["send"] is False

    # Next successful scan clears fetch_failing.
    ok_res = routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    assert ok_res["forward"]["send"] is False
    with h.ledger.view() as conn:
        att_after = inbox_mod.attention(
            conn, h.ledger.storage, h.config, routine_mod.load_cache(home)
        )
    assert not [r for r in att_after["routine"] if r.get("state") == "fetch_failing"]


@pytest.mark.use_case(UC)
def test_missing_auth_token_never_falls_back_to_active_account(home: Home, tmp_path: Path) -> None:
    fake = FakeGhApi(
        tmp_path,
        {"tokens": {}, "issues": [_issue_92()], "comments": {}},
    )
    h = Harness(home, _repo_config(since="2026-12-10T00:00:00Z"))
    # Even when ambient GH_TOKEN / GITHUB_TOKEN exist in the outer env (F2 regression),
    # gh auth token must not see them and gh api must get GH_TOKEN=none and no GITHUB_TOKEN.
    ambient_env = {
        **fake.env("routine-1"),
        "GH_TOKEN": "ambient-wrong",
        "GITHUB_TOKEN": "ambient-gh-wrong",
    }
    routine_srv = _start_routine(h, ambient_env)
    routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    calls = fake.read_state()["calls"]
    auth_calls = [c for c in calls if c["args"][:2] == ["auth", "token"]]
    api_calls = [c for c in calls if c["args"][:1] == ["api"]]
    assert auth_calls and auth_calls[0]["gh_token"] is None
    assert auth_calls[0]["github_token"] is None
    assert api_calls and api_calls[0]["gh_token"] == "none"
    assert api_calls[0]["github_token"] is None


@pytest.mark.use_case(UC)
def test_issue_claim_command_id_replay_and_conflict(home: Home, tmp_path: Path) -> None:
    fake = FakeGhApi(
        tmp_path,
        {
            "tokens": {"work-bot": "tok-1"},
            "login": "work-bot",
            "issues": [_issue_92(), {**_issue_92(), "number": 93, "title": "Second"}],
            "comments": {},
        },
    )
    h = Harness(home, _repo_config(since="2026-12-10T00:00:00Z"))
    routine_srv = _start_routine(h, fake.env("routine-1"))
    orch_srv = Server(h.home, fake.env(ORCH.session_id or "orch-1"), h.home.root)
    routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})

    first = orch_srv.call("issue_claim", {"repo": "example-app", "number": 92, "command_id": "c-1"})
    assert first["status"] == "claimed" and first["duplicate"] is False
    assert len([c for c in fake.read_state()["calls"] if "POST" in c["args"]]) == 1

    # Retrying with the same command_id replays cleanly with status and without touching GitHub.
    replay = orch_srv.call(
        "issue_claim", {"repo": "example-app", "number": 92, "command_id": "c-1"}
    )
    assert replay["duplicate"] is True
    assert replay["status"] == "claimed"
    assert replay["claim_id"] == first["claim_id"]
    assert len([c for c in fake.read_state()["calls"] if "POST" in c["args"]]) == 1

    # Reusing the same command_id with different arguments raises command_conflict cleanly.
    with pytest.raises(TswError) as exc:
        orch_srv.call("issue_claim", {"repo": "example-app", "number": 93, "command_id": "c-1"})
    assert exc.value.details.get("reason") == "command_conflict"


@pytest.mark.use_case(UC)
def test_optimistic_lock_claim_win_idempotency_handle_and_brief_injection(
    home: Home, tmp_path: Path
) -> None:
    fake = FakeGhApi(
        tmp_path,
        {
            "tokens": {"work-bot": "tok-1"},
            "login": "work-bot",
            "issues": [_issue_92()],
            "comments": {},
        },
    )
    h = Harness(home, _repo_config(since="2026-12-10T00:00:00Z"))
    routine_srv = _start_routine(h, fake.env("routine-1"))
    orch_srv = Server(h.home, fake.env(ORCH.session_id or "orch-1"), h.home.root)

    # Scan #92 first.
    routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    att = orch_srv.call("attention", {})
    assert len(att["issues"]) == 1 and att["issues"][0]["number"] == 92

    # Claim via alias "app": clean win.
    claimed = orch_srv.call("issue_claim", {"repo": "app", "number": 92})
    assert claimed["status"] == "claimed"
    assert [e["type"] for e in claimed["events"]] == ["routine.issue_claimed"]
    assert len(fake.read_state()["comments"]["92"]) == 1

    # Re-calling issue_claim is idempotent and does NOT post a second comment.
    again = orch_srv.call("issue_claim", {"repo": "example-app", "number": 92})
    assert again["status"] == "claimed" and again["already_recorded"] is True
    assert again["events"] == []
    assert len(fake.read_state()["comments"]["92"]) == 1

    # Handle as waiting_user first -> still listed in attention with waiting_user=True.
    orch_srv.call(
        "issue_handle",
        {"repo": "example-app", "number": 92, "outcome": "waiting_user", "note": "问用户确认"},
    )
    att_wait = orch_srv.call("attention", {})
    assert att_wait["issues"][0]["waiting_user"] is True
    assert att_wait["issues"][0]["note"] == "问用户确认"

    # Register task T001 and resolve issue as task -> disappears from attention.
    h.register("T001", repo="example-app")
    h.plan("T001")
    orch_srv.call(
        "issue_handle",
        {"repo": "example-app", "number": 92, "outcome": "task", "task_id": "T001"},
    )
    assert orch_srv.call("attention", {})["issues"] == []

    # Final outcome cannot be handled again.
    with pytest.raises(TswError) as exc:
        orch_srv.call(
            "issue_handle",
            {"repo": "example-app", "number": 92, "outcome": "ignored", "note": "late"},
        )
    assert exc.value.details.get("reason") == "issue_handled"

    # Dispatch T001 (linked to #92) and T002 (unlinked): only T001's brief gets issue guidance.
    h.dispatch("T001")
    brief1 = (home.root / "runs" / "T001" / "a1" / "brief.md").read_text(encoding="utf-8")
    assert "## 关联 GitHub issue" in brief1
    assert "example-org/example-app#92" in brief1
    assert "gh issue comment 92" in brief1
    assert "Closes https://github.com/example-org/example-app/issues/92" in brief1

    h.register("T002", repo="example-app")
    h.plan("T002")
    h.dispatch("T002")
    brief2 = (home.root / "runs" / "T002" / "a1" / "brief.md").read_text(encoding="utf-8")
    assert "## 关联 GitHub issue" not in brief2


@pytest.mark.use_case(UC)
def test_optimistic_lock_already_claimed_closed_and_lost_race(home: Home, tmp_path: Path) -> None:
    fake = FakeGhApi(
        tmp_path,
        {
            "tokens": {"work-bot": "tok-1"},
            "login": "work-bot",
            "issues": [
                _issue_92(),
                {**_issue_92(), "number": 93, "title": "Already claimed"},
                {**_issue_92(), "number": 94, "title": "Lost race delete"},
                {**_issue_92(), "number": 95, "title": "Lost race patch"},
            ],
            "comments": {
                "93": [
                    {
                        "id": 50,
                        "html_url": "https://github.com/example-org/example-app/issues/93#issuecomment-50",
                        "user": {"login": "other-bot"},
                        "created_at": "2026-12-10T07:30:00Z",
                        "body": (
                            '<!-- tsw-claim: {"claim_id":"rival-1","account":"other-bot"} -->'
                            "\nclaimed"
                        ),
                    }
                ]
            },
        },
    )
    h = Harness(home, _repo_config(since="2026-12-10T00:00:00Z"))
    routine_srv = _start_routine(h, fake.env("routine-1"))
    orch_srv = Server(h.home, fake.env(ORCH.session_id or "orch-1"), h.home.root)
    routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})

    # 1) Already claimed before we post.
    res93 = orch_srv.call("issue_claim", {"repo": "example-app", "number": 93})
    assert res93["status"] == "already_claimed"
    assert res93["winner"]["claim_id"] == "rival-1"
    assert res93["events"] == []
    assert len(fake.read_state()["comments"]["93"]) == 1

    # 2) Closed issue before we claim.
    st = fake.read_state()
    for item in st["issues"]:
        if item["number"] == 92:
            item["state"] = "closed"
    fake.set_state(st)
    res92 = orch_srv.call("issue_claim", {"repo": "example-app", "number": 92})
    assert res92["status"] == "closed" and res92["events"] == []

    # 3) Concurrent race lost -> our comment is deleted.
    st = fake.read_state()
    st["inject_race_comment"] = {
        "id": 200,
        "html_url": "https://github.com/example-org/example-app/issues/94#issuecomment-200",
        "user": {"login": "rival"},
        "created_at": "2026-12-10T08:00:59Z",
        "body": '<!-- tsw-claim: {"claim_id":"rival-2","account":"rival"} -->\nclaimed',
    }
    st["force_post_id"] = 201
    fake.set_state(st)
    res94 = orch_srv.call("issue_claim", {"repo": "example-app", "number": 94})
    assert res94["status"] == "lost_race"
    assert res94["winner"]["claim_id"] == "rival-2"
    assert res94["withdrawn"] is True
    assert res94["events"] == []
    assert [c["id"] for c in fake.read_state()["comments"]["94"]] == [200]

    # 4) Concurrent race lost when DELETE fails -> falls back to PATCH with withdrawn marker.
    st = fake.read_state()
    st["fail_delete"] = True
    st["inject_race_comment"] = {
        "id": 300,
        "html_url": "https://github.com/example-org/example-app/issues/95#issuecomment-300",
        "user": {"login": "rival"},
        "created_at": "2026-12-10T08:00:59Z",
        "body": '<!-- tsw-claim: {"claim_id":"rival-3","account":"rival"} -->\nclaimed',
    }
    st["force_post_id"] = 301
    fake.set_state(st)
    res95 = orch_srv.call("issue_claim", {"repo": "example-app", "number": 95})
    assert res95["status"] == "lost_race" and res95["withdrawn"] is True
    patched = next(c for c in fake.read_state()["comments"]["95"] if c["id"] == 301)
    assert "tsw-claim-withdrawn" in patched["body"]
    assert "<!-- tsw-claim:" not in patched["body"]


@pytest.mark.use_case(UC)
def test_config_change_requires_user_source_for_repo_issues(home: Home) -> None:
    h = Harness(
        home,
        {
            "repositories": {
                "example-app": {"provider": "github", "repository": "example-org/example-app"}
            }
        },
    )
    with pytest.raises(TswError) as exc:
        h.run(
            "config_change",
            ops=[
                {"op": "set", "path": "repositories.example-app.issues", "value": {"watch": True}}
            ],
            reason="enable issue scan",
        )
    assert exc.value.details.get("reason") == "g_user"


@pytest.mark.use_case(UC)
def test_pr_review_edge_cases_truncation_reconcile_quiesce_version_and_hosts(
    home: Home, tmp_path: Path
) -> None:
    # 1) Truncated 4-page scan does NOT advance issue_read.
    full_page = [
        {
            **_issue_92(),
            "number": 1000 + i,
            "created_at": "2026-12-10T07:00:00Z",
        }
        for i in range(50)
    ]
    fake = FakeGhApi(
        tmp_path,
        {
            "tokens": {"work-bot": "tok-1"},
            "login": "work-bot",
            "pages": [full_page, full_page, full_page, full_page],
            "issues": [_issue_92()],
            "comments": {},
        },
    )
    h = Harness(home, _repo_config(since="2026-12-10T00:00:00Z"))
    routine_srv = _start_routine(h, fake.env("routine-1"))
    orch_srv = Server(h.home, fake.env(ORCH.session_id or "orch-1"), h.home.root)

    res = routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    assert "分页上限" in res["forward"]["message"]
    assert "example-app" not in (routine_mod.load_cache(home).get("issue_read") or {})

    # Switch back to single-page scan with #92.
    st = fake.read_state()
    st.pop("pages", None)
    fake.set_state(st)
    routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "example-app"})
    assert "example-app" in (routine_mod.load_cache(home).get("issue_read") or {})

    # 2) expected_version mismatch is rejected BEFORE any GitHub POST.
    h.register("T001", repo="example-app")
    before_posts = len([c for c in fake.read_state()["calls"] if "POST" in c["args"]])
    with pytest.raises(TswError) as exc:
        orch_srv.call(
            "issue_claim",
            {"repo": "example-app", "number": 92, "task_id": "T001", "expected_version": 999},
        )
    assert exc.value.details.get("reason") == "version_conflict"
    assert len([c for c in fake.read_state()["calls"] if "POST" in c["args"]]) == before_posts

    # 3) Quiesced data directory refuses issue_claim BEFORE any GitHub POST.
    h.ledger.storage.quiesce()
    try:
        with pytest.raises(TswError) as qexc:
            orch_srv.call("issue_claim", {"repo": "example-app", "number": 92})
        assert qexc.value.code.value == "QUIESCED"
        assert len([c for c in fake.read_state()["calls"] if "POST" in c["args"]]) == before_posts
    finally:
        h.ledger.storage.resume_writes()

    # 4) Comment list hitting 10 full pages fails instead of claiming or misjudging lost_race.
    st = fake.read_state()
    st["full_comment_pages"] = True
    fake.set_state(st)
    with pytest.raises(TswError) as cexc:
        orch_srv.call("issue_claim", {"repo": "example-app", "number": 92})
    assert cexc.value.details.get("reason") == "gh_failed"
    assert "分页上限" in str(cexc.value)
    assert len([c for c in fake.read_state()["calls"] if "POST" in c["args"]]) == before_posts

    # 5) POST succeeds then readback fails -> retry reconciles our own claim without second POST.
    st = fake.read_state()
    st.pop("full_comment_pages", None)
    st["fail_reread_after_post"] = True
    fake.set_state(st)
    with pytest.raises(TswError) as rexc:
        orch_srv.call("issue_claim", {"repo": "example-app", "number": 92})
    assert rexc.value.details.get("reason") == "gh_failed"
    posts_after_first = len([c for c in fake.read_state()["calls"] if "POST" in c["args"]])
    assert posts_after_first == before_posts + 1

    reconciled = orch_srv.call("issue_claim", {"repo": "example-app", "number": 92})
    assert reconciled["status"] == "claimed" and reconciled["reconciled"] is True
    assert [e["type"] for e in reconciled["events"]] == ["routine.issue_claimed"]
    assert len([c for c in fake.read_state()["calls"] if "POST" in c["args"]]) == posts_after_first


@pytest.mark.use_case(UC)
def test_same_repository_slug_on_different_hosts_stay_isolated(home: Home, tmp_path: Path) -> None:
    fake = FakeGhApi(
        tmp_path,
        {
            "tokens": {"bot-pub": "t-pub", "bot-ent": "t-ent"},
            "issues": [_issue_92()],
            "comments": {},
        },
    )
    cfg = {
        "accounts": {
            "pub": {"provider": "github", "host": "github.com", "account": "bot-pub"},
            "ent": {"provider": "github", "host": "corp.ghe.com", "account": "bot-ent"},
        },
        "repositories": {
            "app-pub": {
                "provider": "github",
                "host": "github.com",
                "repository": "example-org/example-app",
                "auth_profile": "pub",
                "issues": {"watch": True, "since": "2026-12-10T00:00:00Z"},
            },
            "app-ent": {
                "provider": "github",
                "host": "corp.ghe.com",
                "repository": "example-org/example-app",
                "auth_profile": "ent",
                "issues": {"watch": True, "since": "2026-12-10T00:00:00Z"},
            },
        },
    }
    h = Harness(home, cfg)
    routine_srv = _start_routine(h, fake.env("routine-1"))
    orch_srv = Server(h.home, fake.env(ORCH.session_id or "orch-1"), h.home.root)

    r_pub = routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "app-pub"})
    r_ent = routine_srv.call("routine_run", {"job_id": "issue-scan", "repo": "app-ent"})
    assert [e["type"] for e in r_pub["events"]] == ["routine.issue_seen"]
    assert [e["type"] for e in r_ent["events"]] == ["routine.issue_seen"]
    assert r_pub["events"][0]["data"]["host"] == "github.com"
    assert r_ent["events"][0]["data"]["host"] == "corp.ghe.com"

    # Handling on github.com does not affect corp.ghe.com.
    orch_srv.call(
        "issue_handle",
        {"repo": "app-pub", "number": 92, "outcome": "ignored", "note": "public ignored"},
    )
    att = orch_srv.call("attention", {})
    assert len(att["issues"]) == 1 and att["issues"][0]["host"] == "corp.ghe.com"
