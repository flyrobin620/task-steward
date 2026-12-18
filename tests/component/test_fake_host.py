"""The core's extension points, driven by a second host: the fake host plugin
(``tests/fixtures/fake_host``, DN049 §5.3, T405).

Every behavior the Claude Code host does not use is here: rendering with slot texts (all given,
one missing), attempt_start without a worktree, registering the worktree the host made, the
calling session from ``_meta`` in a shared MCP process, the binding mark, the guard on neutral
actions and its fallback when the host's input cannot be read, review in the registered
worktree, the archive order, and deliveries confirmed and listed for sending again. The fake
host stands in for the platform; the core is real (testing-layers.md).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.machine_harness import MACHINE, Harness
from tsw import lease
from tsw.errors import TswError
from tsw.home import Home, claiming_home
from tsw.host import render
from tsw.host.guard import run_hook
from tsw.host.identity import SESSION_ENV, resolve
from tsw.host.mcp import Server
from tsw.ledger import Ledger
from tsw.machine import session_titles
from tsw.plugins import registry, words
from tsw.review import run as review_run
from tsw.roles import worker_copy

pytestmark = pytest.mark.use_case("UC-HOST-015")
FAKE = "tests.fixtures.fake_host"


@pytest.fixture(autouse=True)
def fake_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TSW_PLUGINS", FAKE)
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def checkout(tmp_path: Path) -> Path:
    """A local checkout whose only remote ``origin`` has ``main`` with one commit."""
    origin, repo = tmp_path / "origin.git", tmp_path / "src" / "demo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    for key, value in (
        ("user.name", "t"),
        ("user.email", "t@example.com"),
        ("core.autocrlf", "false"),
    ):
        git(repo, "config", key, value)
    (repo / "AGENTS.md").write_text("# demo\n", encoding="utf-8")
    git(repo, "add", "AGENTS.md")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    git(repo, "remote", "set-head", "origin", "main")
    return repo


def host_worktree(repo: Path, where: Path, branch: str) -> Path:
    """What the host does on creating a session: a worktree of its own, off the remote."""
    git(repo, "worktree", "add", "-q", "-b", branch, str(where), "origin/main")
    return where


def fake_harness(home: Home, repo: Path | None, **config: Any) -> Harness:
    settings: dict[str, Any] = {
        "plugins": {
            "host_integration": "fake-host",
            "sessions": ["fake-app", "codex-app-server", "codex-exec"],
            "human_channels": ["in-session"],
        },
        "roles": {
            "orchestrator": {"session": "fake-app"},
            "worker": {"session": "fake-app"},
            "routine": {"session": "fake-app"},
            "reviewer": {"session": "codex-app-server"},
        },
        "scheduling": {"spare": {"enabled": False, "count": 0, "max_age_hours": 24}},
        "update": {"auto_on_app_close": False},
        **config,
    }
    if repo is not None:
        settings["repositories"] = {
            "demo": {
                "path": str(repo),
                "aliases": ["d"],
                "host_project": "proj-demo",
                "base_ref": "origin/main",
            }
        }
    return Harness(home, settings)


def start(h: Harness, task_id: str, purpose: str = "dispatch") -> dict[str, Any]:
    h.register(task_id)
    h.plan(task_id)
    if purpose == "dispatch":
        h.run("task_dispatch", task_id=task_id, user_turn=True)
    return h.run("attempt_start", task_id=task_id, purpose=purpose, user_turn=True)


# ---------------------------------------------------------------------- render (DN049 §3.5)


def test_the_host_renders_its_own_text_into_every_slot(home: Home) -> None:
    written = registry.host("fake-host").render_instructions(home)
    copy = worker_copy(home.root).read_text(encoding="utf-8")
    assert worker_copy(home.root) in written and (home.root / "AGENTS.md") in written
    assert "[fake worker-2]" in copy and "<!-- slot" not in copy
    # Claude Code's words do not leak into another host's instructions.
    skill = (home.root / ".fake" / "skills" / "tsw-orchestrate" / "SKILL.md").read_text("utf-8")
    assert "mcp__ccd" not in copy + skill and "wrap_up" not in copy
    # Neither the app's name nor its turn tools reach any skill of another host (review r8 F11).
    for found in (home.root / ".fake" / "skills").rglob("SKILL.md"):
        text = found.read_text(encoding="utf-8")
        assert "Claude app" not in text and "wrap_up" not in text, found
    assert not (home.root / ".claude").exists()


def test_a_slot_the_host_gives_no_text_for_refuses_the_render(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TSW_FAKE_MISSING_SLOT", "worker-3")
    with pytest.raises(TswError) as refused:
        registry.host("fake-host").render_instructions(home)
    assert refused.value.details["reason"] == "slot_missing"
    assert refused.value.details["missing"] == ["worker-3"]


def test_slots_render_byte_for_byte_without_texts() -> None:
    source = "a\n<!-- slot: x -->\nb\n<!-- /slot -->\nc"
    assert render.slotted(source, None) == "a\nb\nc"
    assert render.slotted(source, {"x": "B"}) == "a\nB\nc"
    with pytest.raises(TswError):
        render.slotted("<!-- slot: x -->\nb\n", None)


# ---------------------------------------------------------------- worktrees (DN049 §3.2)


def test_attempt_start_makes_no_worktree_and_says_what_the_host_needs(
    home: Home, tmp_path: Path
) -> None:
    repo = checkout(tmp_path)
    h = fake_harness(home, repo)
    registry.host("fake-host").render_instructions(home)
    started = start(h, "T001")
    data = started["events"][0]["data"]
    assert "worktree" not in data
    assert not (home.root / "work" / "T001" / "a1" / "demo").exists()
    assert (home.root / "work" / "T001" / "a1").is_dir()  # the execution directory still is
    create = started["create"]
    assert create["host_project"] == "proj-demo" and create["base"] == "origin/main"
    assert create["repo"] == "demo" and create["branch"]
    # The session is started before it is registered: its prompt carries the binding mark.
    assert data["binding"] in started["prompt"]


def test_a_repository_without_a_host_project_is_refused(home: Home, tmp_path: Path) -> None:
    repo = checkout(tmp_path)
    h = fake_harness(home, None)
    h.config.values["repositories"] = {"demo": {"path": str(repo), "base_ref": "origin/main"}}
    registry.host("fake-host").render_instructions(home)
    with pytest.raises(TswError) as refused:
        start(h, "T001")
    assert refused.value.details["reason"] == "host_project_missing"


def test_the_receipt_registers_the_worktree_the_host_made(home: Home, tmp_path: Path) -> None:
    repo = checkout(tmp_path)
    h = fake_harness(home, repo)
    registry.host("fake-host").render_instructions(home)
    started = start(h, "T001")
    data = started["events"][0]["data"]
    made = host_worktree(repo, tmp_path / "app-worktrees" / "t1", "app/t001")
    base = {
        "task_id": "T001",
        "attempt": data["attempt"],
        "generation": data["generation"],
        "outcome": "created",
        "session_ref": "fake-w1",
        "brief_delivered": True,
    }
    # The worktree is required, and must be the configured repository's.
    with pytest.raises(TswError) as missing:
        h.run("attempt_reconcile", **base)
    assert missing.value.details["reason"] == "worktree_missing"
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    with pytest.raises(TswError) as wrong:
        h.run("attempt_reconcile", **base, worktree={"path": str(other), "branch": "main"})
    assert wrong.value.details["reason"] == "worktree_rejected"
    out = h.run("attempt_reconcile", **base, worktree={"path": str(made), "branch": "app/t001"})
    adopted = [e for e in out["events"] if e["type"] == "attempt.worktree_adopted"]
    assert adopted and adopted[0]["data"]["path"] == str(made)
    assert adopted[0]["data"]["branch"] == "app/t001" and adopted[0]["data"]["source"] == "host"
    # The worker may write in it; its MCP lists the worker's tools there.
    env = {SESSION_ENV: "fake-w1"}
    with h.ledger.view() as conn:
        who = resolve(conn, home, env, made)
    assert who.role == "worker" and who.cwd_consistent
    assert any(Path(r) == made for r in who.writable_roots)
    # The worktree's own git directory names the data directory; it claims nothing unless the
    # data directory claims its sessions.
    git_dir = Path(git(made, "rev-parse", "--path-format=absolute", "--git-dir"))
    assert (git_dir / "tsw-claim").read_text(encoding="utf-8") == str(home.root)
    assert claiming_home(made) is None
    # A brief delivery is kept until the worker's next call confirms it (durable_delivery).
    assert h.query("SELECT kind, confirmed_at FROM deliveries") == [
        {"kind": "brief", "confirmed_at": None}
    ]
    server = Server(home, env, made)
    server.machine = MACHINE
    server.call("whoami", {})
    assert h.query("SELECT confirmed_at IS NOT NULL AS done FROM deliveries") == [{"done": 1}]
    # Review reads the registered worktree.
    with h.ledger.view() as conn:
        row = dict(conn.execute("SELECT * FROM tasks WHERE task_id = 'T001'").fetchone())
        attempt = dict(conn.execute("SELECT * FROM attempts WHERE task_id = 'T001'").fetchone())
    ctx = SimpleNamespace(home=home, config=h.config, ledger=h.ledger)
    found = review_run._workdir(ctx, row, attempt)  # type: ignore[arg-type]  # pyright: ignore
    assert found == made


def test_unconfirmed_deliveries_are_listed_for_sending_again(home: Home, tmp_path: Path) -> None:
    repo = checkout(tmp_path)
    h = fake_harness(home, repo)
    registry.host("fake-host").render_instructions(home)
    data = start(h, "T001")["events"][0]["data"]
    made = host_worktree(repo, tmp_path / "wt", "app/t001")
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt=data["attempt"],
        generation=data["generation"],
        outcome="created",
        session_ref="fake-w1",
        brief_delivered=True,
        worktree={"path": str(made)},
    )
    assert "unconfirmed_deliveries" not in h.run("sync")
    h.clock.now = "2026-11-05T00:30:00Z"
    listed = h.run("sync")["unconfirmed_deliveries"]
    assert [d["kind"] for d in listed] == ["brief"] and listed[0]["task_id"] == "T001"


def test_archiving_waits_until_the_host_worktree_holds_no_work(home: Home, tmp_path: Path) -> None:
    repo = checkout(tmp_path)
    h = fake_harness(home, repo)
    registry.host("fake-host").render_instructions(home)
    data = start(h, "T001")["events"][0]["data"]
    made = host_worktree(repo, tmp_path / "wt", "app/t001")
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt=data["attempt"],
        generation=data["generation"],
        outcome="created",
        session_ref="fake-w1",
        brief_delivered=True,
        worktree={"path": str(made)},
    )
    row = {"task_id": "T001", "attempt": data["attempt"], "adapter": "fake-app"}

    hold = session_titles._hold_archive  # pyright: ignore[reportPrivateUsage]

    def held() -> list[str]:
        with h.ledger.view() as conn:
            return hold(conn, h.config, row)

    (made / "draft.txt").write_text("not committed\n", encoding="utf-8")
    assert any("未提交" in p for p in held())
    git(made, "add", "draft.txt")
    git(made, "commit", "-q", "-m", "draft")
    assert any("推送" in p for p in held())
    git(made, "push", "-q", "origin", "app/t001")
    assert held() == []
    # Claude Code's sessions keep the worktree tsw made: never held.
    with h.ledger.view() as conn:
        claude_row = {**row, "adapter": "claude-app"}
        assert hold(conn, h.config, claude_row) == []


# ------------------------------------------------------------ identity (DN049 §3.3)


def test_one_mcp_process_takes_each_calls_session_from_meta(home: Home, tmp_path: Path) -> None:
    repo = checkout(tmp_path)
    h = fake_harness(home, repo)
    registry.host("fake-host").render_instructions(home)
    data = start(h, "T001")["events"][0]["data"]
    made = host_worktree(repo, tmp_path / "wt", "app/t001")
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt=data["attempt"],
        generation=data["generation"],
        outcome="created",
        session_ref="fake-w1",
        brief_delivered=True,
        worktree={"path": str(made)},
    )
    # One server, started without a session in its environment, serves two sessions.
    server = Server(home, {"TSW_HOST": "fake"}, home.root)
    server.machine = MACHINE

    def whoami(session: str) -> dict[str, Any]:
        reply = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "whoami", "arguments": {}, "_meta": {"fake/sessionId": session}},
            }
        )
        return json.loads(reply[0]["result"]["content"][0]["text"])

    assert whoami("fake-w1")["role"] == "worker"
    assert whoami("orch-1")["role"] == "orchestrator"


def test_a_session_that_names_its_binding_mark_is_pending_even_in_the_data_directory(
    home: Home,
) -> None:
    h = fake_harness(home, None)
    registry.host("fake-host").render_instructions(home)
    h.register("T001")  # the default repository has no checkout: no worktree
    h.plan("T001")
    started = h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)
    binding = started["events"][0]["data"]["binding"]
    # Without the mark a session in the data directory would be the main session.
    server = Server(home, {SESSION_ENV: "fake-w2"}, home.root)
    server.machine = MACHINE
    who = server.call("whoami", {"binding": binding})
    assert who["pending"] is True and who["pending_role"] == "worker"
    assert who["task_id"] == "T001"
    with pytest.raises(TswError) as waiting:
        server.call("task_read", {"task_id": "T001"})
    assert waiting.value.details["reason"] == "not_bound"
    # The main session registers it; the data directory counts as its place.
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt=started["events"][0]["data"]["attempt"],
        generation=started["events"][0]["data"]["generation"],
        outcome="created",
        session_ref="fake-w2",
    )
    with h.ledger.view() as conn:
        bound = resolve(conn, home, {SESSION_ENV: "fake-w2"}, home.root)
    assert bound.role == "worker" and bound.phase == "standby" and bound.cwd_consistent
    # A mark nobody issued is refused.
    with pytest.raises(TswError) as unknown:
        Server(home, {SESSION_ENV: "x"}, home.root).call("whoami", {"binding": "tsw-nope"})
    assert unknown.value.details["reason"] == "unknown_binding"


def test_the_tool_list_offers_the_new_inputs_only_to_the_host_that_needs_them(
    home: Home,
) -> None:
    fake_harness(home, None)
    server = Server(home, {SESSION_ENV: "orch-1"}, home.root)
    with Ledger(home).view() as conn:
        who = resolve(conn, home, {SESSION_ENV: "orch-1"}, home.root)
    tools = {t["name"]: t for t in server.tools(who)}
    assert "binding" in tools["whoami"]["inputSchema"].get("properties", {})
    assert "worktree" in tools["attempt_reconcile"]["inputSchema"]["properties"]
    # The descriptions name the host's tools.
    assert "fake_create_session" in json.dumps(tools["attempt_start"], ensure_ascii=False)
    assert "start_session" not in tools["attempt_start"]["description"]


# ---------------------------------------------------------------- guard (DN049 §3.4)


def test_the_guard_decides_on_neutral_actions_in_the_hosts_format(
    home: Home, tmp_path: Path
) -> None:
    repo = checkout(tmp_path)
    h = fake_harness(home, repo)
    registry.host("fake-host").render_instructions(home)
    data = start(h, "T001")["events"][0]["data"]
    made = host_worktree(repo, tmp_path / "wt", "app/t001")
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt=data["attempt"],
        generation=data["generation"],
        outcome="created",
        session_ref="fake-w1",
        brief_delivered=True,
        worktree={"path": str(made)},
    )

    def hook(event: str, **payload: Any) -> str:
        found = run_hook(event, home, {}, json.dumps(payload), host="fake-host")
        assert found.exit_code == 0
        return found.stdout

    inside = hook(
        "preToolUse",
        sessionId="fake-w1",
        cwd=str(made),
        toolName="write_file",
        toolArgs={"path": str(made / "a.py")},
    )
    assert inside == "{}"
    outside = json.loads(
        hook(
            "preToolUse",
            sessionId="fake-w1",
            cwd=str(made),
            toolName="write_file",
            toolArgs={"path": str(tmp_path / "elsewhere.py")},
        )
    )
    # Outside the data directory: the host's and the user's (decision 0008).
    assert outside == {}
    generated = json.loads(
        hook(
            "preToolUse",
            sessionId="fake-w1",
            cwd=str(made),
            toolName="write_file",
            toolArgs={"path": str(home.root / "fake-settings.json")},
        )
    )
    assert generated["permissionDecisionReason"].startswith("CC-B2 ")
    owned = json.loads(
        hook(
            "preToolUse",
            sessionId="fake-w1",
            cwd=str(made),
            toolName="write_file",
            toolArgs={"path": str(home.root / "ledger" / "x")},
        )
    )
    assert owned["permissionDecision"] == "deny"
    assert owned["permissionDecisionReason"].startswith("CC-B1 ")
    # The session id comes from the hook input, not the process environment.
    started = json.loads(hook("sessionStart", sessionId="fake-w1", cwd=str(made)))
    assert "T001" in started["additionalContext"]
    # The host's own event the codec answers by itself.
    meta = json.loads(hook("preMcpToolCall", sessionId="fake-w1"))
    assert meta == {"metaToUse": {"fake/sessionId": "fake-w1"}}
    # Input the host's codec cannot read: allowed with the host's own "allow", never an error.
    assert hook("preToolUse", explode=True) == "{}"
    # The rules' words for this host.
    with words.using(registry.host("fake-host")):
        assert words.w("send_message") == "fake_send"


def test_an_unknown_host_or_missing_data_directory_allows(home: Home, tmp_path: Path) -> None:
    del home
    result = subprocess.run(
        [
            "python",
            "-X",
            "utf8",
            str(Path(__file__).resolve().parents[2] / "plugin" / "bin" / "tsw_launch.py"),
            "guard",
            "preToolUse",
            "--host",
            "fake-host",
            "--home",
            str(tmp_path / "nowhere"),
        ],
        input="{}",
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "{}"
