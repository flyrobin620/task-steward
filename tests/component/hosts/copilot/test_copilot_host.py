"""The Copilot app host plugin on the real core (CP006–CP019, T406): render, a worker in the
worktree the app made, the guard on the app's hook input, the calling session from ``_meta``, and
tsw's wiring in the app's personal configuration.

The app is the platform replaced here: its worktree is made with git as the app does
(``git worktree add`` off the remote), its hook input is the recorded shapes
(tests/fixtures/copilot) and ``COPILOT_HOME`` is a temporary folder. The core is real.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.copilot import payload
from tests.machine_harness import MACHINE, Harness
from tsw import direct, lease
from tsw.errors import TswError
from tsw.guard.rules import Rules
from tsw.home import Home
from tsw.host.guard import run_hook
from tsw.host.identity import SESSION_ENV, resolve
from tsw.host.mcp import Server
from tsw.hosts.copilot import install, integration
from tsw.ledger import Ledger
from tsw.machine.base import Caller
from tsw.plugins import registry
from tsw.roles import worker_copy

pytestmark = pytest.mark.use_case("UC-HOST-015")
WORKER = "5e1f0c2a-0000-4000-8000-0000000000a1"


@pytest.fixture(autouse=True)
def copilot_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for key in ("COPILOT_AGENT_SESSION_ID", "COPILOT_SESSION_CWD", "TSW_HOST"):
        monkeypatch.delenv(key, raising=False)
    folder = tmp_path / "copilot-home"
    monkeypatch.setenv("COPILOT_HOME", str(folder))
    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)
    return folder


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def checkout(tmp_path: Path) -> Path:
    origin, repo = tmp_path / "origin.git", tmp_path / "src" / "demo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
        git(repo, "config", key, value)
    (repo / "AGENTS.md").write_text("# demo\n", encoding="utf-8")
    git(repo, "add", "AGENTS.md")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    return repo


def app_worktree(repo: Path, tmp_path: Path, branch: str = "yanh-t001") -> Path:
    """What the app does on ``create_session`` with ``workspace_type: "worktree"``."""
    where = tmp_path / "copilot-worktrees" / "demo" / "probable-dollop"
    git(repo, "worktree", "add", "-q", "-b", branch, str(where), "origin/main")
    return where


def harness(home: Home, repo: Path | None) -> Harness:
    settings: dict[str, Any] = dict(registry.host("copilot").default_config())
    settings["plugins"] = {**settings["plugins"], "human_channels": ["in-session"]}
    settings["roles"] = {
        **settings["roles"],
        "reviewer": {"session": "codex-app-server"},
    }
    if repo is not None:
        settings["repositories"] = {
            "demo": {
                "path": str(repo),
                "host_project": "proj-demo",
                "base_ref": "origin/main",
            }
        }
    h = Harness(home, settings)
    registry.host("copilot").render_instructions(home)
    return h


def dispatched(h: Harness, repo: Path, tmp_path: Path) -> tuple[dict[str, Any], Path]:
    h.register("T001")
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    made = app_worktree(repo, tmp_path)
    data = started["events"][0]["data"]
    h.run(
        "attempt_reconcile",
        task_id="T001",
        attempt=data["attempt"],
        generation=data["generation"],
        outcome="created",
        session_ref=WORKER,
        brief_delivered=True,
        worktree={"path": str(made), "branch": "yanh-t001"},
    )
    return started, made


def hook(
    home: Home, event: str, body: dict[str, Any], env: dict[str, str] | None = None
) -> dict[str, Any]:
    out = run_hook(event, home, {} if env is None else env, json.dumps(body), host="copilot")
    assert out.exit_code == 0
    return json.loads(out.stdout)


# ---------------------------------------------------------------------- render (CP006 §2)


def test_render_writes_the_apps_instructions_in_its_words(home: Home) -> None:
    written = registry.host("copilot").render_instructions(home)
    root = home.root
    names = {p.relative_to(root).as_posix() for p in written}
    assert {"AGENTS.md", "roles/worker.md", "copilot/plugin/hooks.json"} <= names
    assert ".github/skills/tsw-orchestrate/SKILL.md" in names
    assert not (root / ".claude").exists() and not (root / "CLAUDE.md").exists()
    for found in [*(root / ".github" / "skills").rglob("SKILL.md"), worker_copy(root)]:
        text = found.read_text(encoding="utf-8")
        assert "<!-- slot" not in text and "mcp__ccd" not in text and "wrap_up" not in text
        assert "<cross-session-message" not in text, found
    orchestrate = (root / ".github" / "skills" / "tsw-orchestrate" / "SKILL.md").read_text("utf-8")
    assert orchestrate.startswith("---\nname: tsw-orchestrate\ndescription: ")
    assert "create_session" in orchestrate and "list_sessions_and_chats" in orchestrate
    for event in ("attempt.start_requested", "routine.start_requested"):
        assert f"`{event}` 事件的 `data.launch_options`" in orchestrate
    assert "kickoff.reasoning_effort" in orchestrate
    assert "kickoff.permission_mode" not in orchestrate
    assert "host_permission_mode" not in orchestrate
    # File links (CP029 §2, T439): both the worker and the main session use stage_file.
    worker = worker_copy(root).read_text(encoding="utf-8")
    assert "只换工具，不改评审内容" in worker and "review_status" in worker
    assert "不再启动原工具" in worker and "专项安全和静态检查照旧" in worker
    agents = (root / "AGENTS.md").read_text(encoding="utf-8")
    for name in ("tsw-orchestrate", "task-intake", "handle-input", "tsw-update", "tsw-demo"):
        skill = (root / ".github" / "skills" / name / "SKILL.md").read_text("utf-8")
        assert "tsw-present_question" in skill and "结束本轮" in skill, name
        assert "CC-B15" in skill and "优先用 GHCP 原生" not in skill, name
    assert "tsw-present_question" in agents and "CC-B15" in agents
    assert "tsw-present_question" not in worker and "tsw-ask_user" in worker
    for text in (worker, agents):
        assert "stage_file" in text and "CP029 §2" in text
        assert "http://127.0.0.1:47800" not in text
        assert "右键选 Open link" not in text
    assert "只给 Dashboard 的 http 链接" not in worker
    assert "CC-B14" in worker and "create_pull_request" in worker
    # The reference wiring names this data directory and the product's launcher.
    hooks_ref = json.loads((root / install.REF_HOOKS).read_text(encoding="utf-8"))
    line = hooks_ref["hooks"]["preToolUse"][0]["powershell"]
    assert str(root) in line and "tsw_launch.py" in line


def test_a_rewrite_whose_sentence_is_gone_refuses_the_render(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tsw.errors import TswError  # noqa: PLC0415

    monkeypatch.setattr(
        integration,
        "REWRITES",
        (*integration.REWRITES, ("orchestrate_skill.md", "这句话不存在", "x")),
    )
    with pytest.raises(TswError) as refused:
        registry.host("copilot").render_instructions(home)
    assert refused.value.details["reason"] == "copilot_rewrite_missing"


def test_render_removes_legacy_orchestrate_skill_and_keeps_unknown_files(
    home: Home, tmp_path: Path
) -> None:
    import contextlib  # noqa: PLC0415
    import os  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    legacy_text = (
        "---\nname: orchestrate\n"
        'description: "TaskSteward 主会话流程"\n'
        "---\n\n# TaskSteward 主会话\n"
    )
    root = home.root
    legacy_gh = root / ".github" / "skills" / "orchestrate"
    legacy_gh.mkdir(parents=True)
    (legacy_gh / "SKILL.md").write_text(legacy_text, encoding="utf-8")
    legacy_claude = root / ".claude" / "skills" / "orchestrate"
    legacy_claude.mkdir(parents=True)
    (legacy_claude / "SKILL.md").write_text(legacy_text, encoding="utf-8")
    (legacy_claude / "notes.txt").write_text("user note", encoding="utf-8")

    registry.host("copilot").render_instructions(home)

    assert (root / ".github" / "skills" / "tsw-orchestrate" / "SKILL.md").is_file()
    assert not legacy_gh.exists()
    assert not (legacy_claude / "SKILL.md").exists()
    assert (legacy_claude / "notes.txt").read_text(encoding="utf-8") == "user note"

    # A user-installed orchestrate skill (not rendered by tsw) is kept untouched.
    (legacy_claude / "SKILL.md").write_text(
        "---\nname: orchestrate\ndescription: Custom user skill\n---\n# Custom\n",
        encoding="utf-8",
    )
    registry.host("copilot").render_instructions(home)
    assert (legacy_claude / "SKILL.md").is_file()

    # A parent .claude directory link pointing outside home.root is never followed.
    import shutil  # noqa: PLC0415

    shutil.rmtree(root / ".claude")
    outside = tmp_path / "outside_claude"
    (outside / "skills" / "orchestrate").mkdir(parents=True)
    outside_skill = outside / "skills" / "orchestrate" / "SKILL.md"
    outside_skill.write_text(legacy_text, encoding="utf-8")
    link = root / ".claude"
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True
        )
    else:
        link.symlink_to(outside, target_is_directory=True)
    try:
        registry.host("copilot").render_instructions(home)
        assert outside_skill.read_text(encoding="utf-8") == legacy_text
    finally:
        with contextlib.suppress(OSError):
            if os.name == "nt":
                link.rmdir()
            else:
                link.unlink()


# ---------------------------------------------------------------- a worker (CP010 §2)


def test_folder_worker_and_routine_use_their_own_launch_options(home: Home) -> None:
    h = harness(home, None)
    roles = h.config.values["roles"]
    roles["worker"].update(model="gpt-6.2-sol", effort="xhigh", permission_mode="ask")
    roles["routine"].update(model="gpt-6.1-sol", effort="medium")
    h.register("T001", kind="research")  # Registered demo project without a git checkout.
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=False)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=False)
    assert "create" not in started
    assert started["events"][0]["data"]["launch_options"] == {
        "mode": "interactive",
        "model": "gpt-6.2-sol",
        "reasoning_effort": "xhigh",
    }
    routine = h.run("routine_start", user_turn=False, command_id="routine-1")["events"][0]["data"]
    assert routine["launch_options"] == {
        "mode": "interactive",
        "model": "gpt-6.1-sol",
        "reasoning_effort": "medium",
    }
    assert routine["effort"] == "medium" and routine["host_permission_mode"] == "auto"
    roles["routine"]["effort"] = "low"
    replay = h.run("routine_start", user_turn=False, command_id="routine-1")
    assert replay["duplicate"] and replay["events"][0]["data"] == routine


def test_dispatch_registers_the_worktree_the_app_made(home: Home, tmp_path: Path) -> None:
    repo = checkout(tmp_path)
    h = harness(home, repo)
    started, made = dispatched(h, repo, tmp_path)
    create = started["create"]
    assert create["host_project"] == "proj-demo" and create["base"] == "origin/main"
    assert started["events"][0]["data"]["launch_options"] == {
        "mode": "interactive",
        "model": h.config.get("roles.worker.model"),
        "reasoning_effort": h.config.get("roles.worker.effort"),
    }
    assert not (home.root / "work" / "T001" / "a1" / "demo").exists()
    assert started["events"][0]["data"]["binding"] in started["prompt"]
    with h.ledger.view() as conn:
        who = resolve(conn, home, {SESSION_ENV: WORKER}, made)
    assert who.role == "worker" and who.cwd_consistent
    assert h.query("SELECT kind FROM deliveries") == [{"kind": "brief"}]  # durable_delivery


def test_the_guard_reads_the_apps_hook_input(
    home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = checkout(tmp_path)
    h = harness(home, repo)
    _, made = dispatched(h, repo, tmp_path)
    # Outside the data directory every file is the app's and the user's (decision 0008).
    elsewhere = {"worktree": made, "outside": tmp_path / "elsewhere"}
    assert hook(home, "preToolUse", payload("preToolUse-create", **elsewhere)) == {}
    assert hook(home, "preToolUse", payload("preToolUse-create-outside", **elsewhere)) == {}
    assert hook(home, "preToolUse", payload("preToolUse-apply_patch", **elsewhere)) == {}
    assert hook(home, "preToolUse", payload("preToolUse-batch", **elsewhere)) == {}
    # tsw's own directories are refused by path (CC-B1), a patch file by file, relative paths
    # under the session's directory.
    values = {"worktree": made, "outside": home.root / "ledger"}
    denied = hook(home, "preToolUse", payload("preToolUse-create-outside", **values))
    assert denied["permissionDecision"] == "deny"
    assert denied["permissionDecisionReason"].startswith("CC-B1 ")
    patched = hook(home, "preToolUse", payload("preToolUse-apply_patch", **values))
    assert patched["permissionDecision"] == "deny"
    # The batch shape: denied as a whole, naming the call.
    batch = hook(home, "preToolUse", payload("preToolUse-batch", **values))
    assert batch["permissionDecision"] == "deny"
    assert batch["permissionDecisionReason"].startswith("create（call_4）")
    # Each call of the batch is decided in the data directory the entry resolved, not one found
    # again from the process environment (DN049 §8, F-T406-1).
    another = tmp_path / "another-home"
    monkeypatch.setenv("TSW_HOME", str(another))
    out = run_hook(
        "preToolUse",
        home,
        {"TSW_HOME": str(another)},
        json.dumps(payload("preToolUse-batch", **values)),
        host="copilot",
    )
    assert json.loads(out.stdout)["permissionDecision"] == "deny"
    # A generated file of the data directory is nobody's to write (CC-B2, CP008 §3).
    owned = hook(
        home,
        "preToolUse",
        {
            **payload("preToolUse-create", **values),
            "toolArgs": {"path": str(home.root / "AGENTS.md")},
        },
    )
    assert owned["permissionDecision"] == "deny"
    # Input that cannot be read is allowed in the app's terms, never an error.
    assert run_hook("preToolUse", home, {}, "not json", host="copilot").stdout == "{}"


def test_timers_need_no_tag_here_and_workers_set_none(home: Home, tmp_path: Path) -> None:
    # The app marks what its timers send (CC-B8's Copilot version, CP008 §3, DN049 §8).
    repo = checkout(tmp_path)
    h = harness(home, repo)
    _, made = dispatched(h, repo, tmp_path)
    timer = {"toolName": "save_session_automation", "toolArgs": {"prompt": "看一下 inbox"}}
    main = {"sessionId": "orch-1", "cwd": "\\\\?\\" + str(home.root), "toolCallId": "c1"}
    assert hook(home, "preToolUse", {**main, **timer}) == {}
    worker = {"sessionId": WORKER, "cwd": "\\\\?\\" + str(made), "toolCallId": "c2"}
    denied = hook(home, "preToolUse", {**worker, **timer})
    assert denied["permissionDecision"] == "deny"
    assert denied["permissionDecisionReason"].startswith("CC-B8 worker 不设定时")
    tagged = {**timer, "toolArgs": {"prompt": "<scheduled-task>x</scheduled-task>"}}
    assert hook(home, "preToolUse", {**worker, **tagged})["permissionDecision"] == "deny"
    # Clearing schedules nothing and stays allowed.
    clear = {"toolName": "save_session_automation", "toolArgs": {"clear": True}}
    assert hook(home, "preToolUse", {**worker, **clear}) == {}


def test_a_session_left_with_its_creation_name_is_renamed_by_itself(
    home: Home, tmp_path: Path
) -> None:
    # get_session gives id and name, no title (CP013); the app lets a session rename only itself
    # (rename_peer false), and renames are best effort (DN037, T423, F-T406-4).
    repo = checkout(tmp_path)
    h = harness(home, repo)
    started, _ = dispatched(h, repo, tmp_path)
    worker = Caller(role="worker", session_id=WORKER, machine=MACHINE)
    h.finalize(worker, "T001")
    h.submit(worker, "T001")
    h.accept("T001")
    direct.perform(
        h.ledger,
        h.config,
        "accept",
        "T001",
        channel="user-cli",
        message_ref="cli:2026-12-07T00:00:00Z:1",
        text="tsw task accept T001",
    )
    name = started["events"][0]["data"]["session_name"]
    shown = {"id": WORKER, "name": name, "path": "C:\\wt", "session_type": "worktree"}
    check = h.run("session_check", task_id="T001", attempt="a1", observed=shown)
    assert check["action"] == "rename" and check["by"] == "session"
    assert check["title"].startswith("[已验收] T001")
    assert check["events"][0]["data"]["observed"] == name
    other = {**shown, "id": "someone-else"}
    with pytest.raises(TswError) as refused:
        h.run("session_check", task_id="T001", attempt="a1", observed=other)
    assert refused.value.details.get("reason") == "session_mismatch"


def test_a_worker_started_before_its_receipt_is_pending_by_its_binding(
    home: Home, tmp_path: Path
) -> None:
    repo = checkout(tmp_path)
    h = harness(home, repo)
    h.register("T001")
    h.plan("T001")
    h.run("task_dispatch", task_id="T001", user_turn=True)
    started = h.run("attempt_start", task_id="T001", purpose="dispatch", user_turn=True)
    made = app_worktree(repo, tmp_path)
    # The kickoff prompt reaches sessionStart wrapped as the creator's message.
    first = payload("sessionStart-worker", worktree=made, prompt=started["prompt"])
    context = hook(home, "sessionStart", first)["additionalContext"]
    assert "T001" in context and "pending" in context
    # Until it is bound it creates no session (CC-B10); its files are the app's (decision 0008).
    assert hook(home, "preToolUse", payload("preToolUse-create", worktree=made)) == {}
    body = {
        "sessionId": first["sessionId"],
        "cwd": first["cwd"],
        "toolName": "create_session",
        "toolArgs": {"name": "x", "project_id": "p", "workspace_type": "worktree"},
    }
    refused = hook(home, "preToolUse", body)
    assert refused["permissionDecision"] == "deny"
    assert "CC-B10" in refused["permissionDecisionReason"]


def test_the_users_words_in_a_worker_are_recorded_and_others_are_not(
    home: Home, tmp_path: Path
) -> None:
    repo = checkout(tmp_path)
    h = harness(home, repo)
    _, made = dispatched(h, repo, tmp_path)
    server = Server(home, {"TSW_HOST": "copilot"}, made)
    server.machine = MACHINE

    def calls(name: str, meta: dict[str, str]) -> dict[str, Any]:
        reply = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": {}, "_meta": meta},
            }
        )
        return json.loads(reply[0]["result"]["content"][0]["text"])

    meta = {"tsw/sessionId": WORKER, "tsw/cwd": "\\\\?\\" + str(made)}
    assert calls("whoami", meta)["role"] == "worker"
    for name in ("peer", "idle", "automation"):
        hook(
            home,
            "userPromptSubmitted",
            payload(f"userPromptSubmitted-{name}", worktree=made, home=home.root),
        )
    assert h.query("SELECT message_id FROM session_messages") == []
    told = hook(home, "userPromptSubmitted", payload("userPromptSubmitted-user", worktree=made))
    recorded = h.query("SELECT message_id, text FROM session_messages")
    assert len(recorded) == 1 and recorded[0]["text"] == "选 A，继续"
    assert recorded[0]["message_id"] in json.dumps(told, ensure_ascii=False)


def test_one_mcp_server_serves_each_calls_session(home: Home, tmp_path: Path) -> None:
    repo = checkout(tmp_path)
    h = harness(home, repo)
    _, made = dispatched(h, repo, tmp_path)
    server = Server(home, {"TSW_HOST": "copilot", "COPILOT_AGENT_SESSION_ID": "orch-1"}, home.root)
    server.machine = MACHINE

    def whoami(meta: dict[str, str]) -> dict[str, Any]:
        reply = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "whoami", "arguments": {}, "_meta": meta},
            }
        )
        return json.loads(reply[0]["result"]["content"][0]["text"])

    assert whoami({"tsw/sessionId": WORKER, "tsw/cwd": str(made)})["role"] == "worker"
    # Without the hook's _meta the server's own environment names the session.
    assert whoami({})["role"] == "orchestrator"
    tools = {
        t["name"]: t
        for t in server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})[0]["result"][
            "tools"
        ]
    }
    assert "create_session" in json.dumps(tools["attempt_start"], ensure_ascii=False)


# ------------------------------------------------------------ wiring (CP006 §1, §5)


def test_the_install_puts_tsws_wiring_beside_the_users_own(
    home: Home, copilot_env: Path, tmp_path: Path
) -> None:
    env = {"COPILOT_HOME": str(copilot_env)}
    copilot_env.mkdir(parents=True)
    mcp = copilot_env / "mcp-config.json"
    mcp.write_text(json.dumps({"mcpServers": {"mine": {"type": "stdio", "command": "x"}}}), "utf-8")
    values = install.desired_env(home.root, "C:\\py\\python.exe")
    data, _ = install.read_settings(env)
    assert data is not None and install.settings_diff(data, values, ())
    report = install.apply_user_settings(env, values, (), tmp_path / "backups")
    assert report["backup"] and Path(report["backup"]).is_file()
    servers = json.loads(mcp.read_text(encoding="utf-8"))["mcpServers"]
    assert set(servers) == {"mine", "tsw"} and servers["tsw"]["env"]["TSW_HOME"] == str(home.root)
    assert (copilot_env / "hooks" / "task-steward.json").is_file()
    data, _ = install.read_settings(env)
    assert data is not None and install.settings_diff(data, values, ()) == []
    # A render keeps the installed Python; the installed copy is then current.
    registry.host("copilot").render_instructions(home)
    assert install.installed_copies(env)[0]["current"] is True
    assert install.update_wiring(env)["updated"] is False
    # The uninstall takes back only tsw's own.
    install.remove_user_settings(env, {}, tmp_path / "backups")
    assert not (copilot_env / "hooks" / "task-steward.json").exists()
    assert set(json.loads(mcp.read_text(encoding="utf-8"))["mcpServers"]) == {"mine"}


def test_a_render_brings_outdated_wiring_up_to_date(home: Home, copilot_env: Path) -> None:
    env = {"COPILOT_HOME": str(copilot_env)}
    assert install.update_wiring(env)["updated"] is False  # nothing installed: nothing done
    install.write_wiring(env, home.root, "C:\\py\\python.exe")
    hooks_file = copilot_env / "hooks" / "task-steward.json"
    hooks_file.write_text("{}", encoding="utf-8")  # an outdated copy
    assert install.installed_copies(env)[0]["current"] is False
    assert install.session_hint(env)
    report = install.update_wiring(env)
    assert report["updated"] is True and install.installed_copies(env)[0]["current"] is True


def test_the_main_session_may_start_its_successor_but_no_unrecorded_worker(home: Home) -> None:
    h = harness(home, None)
    base = {"sessionId": "orch-1", "cwd": "\\\\?\\" + str(home.root), "toolCallId": "c1"}
    successor = {
        **base,
        "toolName": "create_session",
        "toolArgs": {"project_id": "proj-home", "name": "tsw-main-20261206-1200"},
    }
    # Only the data directory's own project gets the exception (CC-B9, CP008 §5, F-T406-8):
    # until it is recorded the successor is refused with the way to record it.
    unknown = hook(home, "preToolUse", successor)
    assert unknown["permissionDecision"] == "deny"
    assert "control.host_project" in unknown["permissionDecisionReason"]
    ops = [{"op": "set", "path": "control.host_project", "value": "proj-home"}]
    h.run("config_change", ops=ops, reason="登记数据目录的项目")
    assert hook(home, "preToolUse", successor) == {}
    # A successor's name in another project (a repository's) is no successor.
    elsewhere = {
        **successor,
        "toolArgs": {"project_id": "proj-demo", "name": "tsw-main-20261206-1200"},
    }
    denied = hook(home, "preToolUse", elsewhere)
    assert denied["permissionDecision"] == "deny"
    assert "proj-demo" in denied["permissionDecisionReason"]
    stranger = {
        **base,
        "toolName": "create_session",
        "toolArgs": {"project_id": "proj-demo", "name": "t999-a1-g1", "workspace_type": "worktree"},
    }
    assert hook(home, "preToolUse", stranger)["permissionDecision"] == "deny"
    folder = {**stranger, "toolArgs": {"project_id": "proj-home", "name": "t999-a1-g1"}}
    assert hook(home, "preToolUse", folder)["permissionDecision"] == "deny"


def test_the_uninstall_keeps_wiring_another_install_put_there(
    home: Home, copilot_env: Path, tmp_path: Path
) -> None:
    env = {"COPILOT_HOME": str(copilot_env)}
    other = tmp_path / "other-home"
    install.write_wiring(env, other, "py.exe")
    owned = {"written_env": install.desired_env(home.root, "py.exe")}
    report = install.remove_user_settings(env, owned, tmp_path / "backups")
    assert report["changed"] == [] and len(report["kept"]) == 2
    assert install.wired_for(env, other) == {"hooks": True, "mcp": True}
    # Its own wiring is taken back.
    mine = {"written_env": install.desired_env(other, "py.exe")}
    assert len(install.remove_user_settings(env, mine, tmp_path / "backups")["changed"]) == 2
    assert not (copilot_env / "hooks" / "task-steward.json").exists()


def test_an_unreadable_mcp_file_leaves_the_hooks_alone(home: Home, copilot_env: Path) -> None:
    env = {"COPILOT_HOME": str(copilot_env)}
    copilot_env.mkdir(parents=True)
    (copilot_env / "mcp-config.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON"):
        install.write_wiring(env, home.root, "py.exe")
    assert not (copilot_env / "hooks" / "task-steward.json").exists()


# ------------------------------------------------------------ native ask_user (CP016, T436)


def test_native_ask_user_records_worker_accept_and_rejects_decline_or_cancel(
    home: Home, tmp_path: Path
) -> None:
    repo = checkout(tmp_path)
    h = harness(home, repo)
    _, made = dispatched(h, repo, tmp_path)
    worker_caller = Caller(role="worker", session_id=WORKER, machine=MACHINE)
    asked = h.run(
        "ask_user",
        worker_caller,
        task_id="T001",
        question="确认设计？",
        options=["确认", "修改"],
        reserved=True,
    )
    req_id = asked["events"][0]["data"]["request_id"]

    def post_ask(text: str, result_type: str = "success") -> dict[str, Any]:
        return hook(
            home,
            "postToolUse",
            {
                "sessionId": WORKER,
                "cwd": "\\\\?\\" + str(made),
                "toolCallId": "call_ask_1",
                "toolName": "ask_user",
                "toolArgs": {"message": "确认设计？"},
                "toolResult": {"resultType": result_type, "textResultForLlm": text},
            },
        )

    # Decline, cancel and non-success results never record an input.session_message.
    declined = post_ask("The user is not available to respond and will review your work later.")
    assert "未记录用户消息" in declined["additionalContext"]
    cancelled = post_ask("User cancelled the request.")
    assert "未记录用户消息" in cancelled["additionalContext"]
    failed = post_ask("User responded: 确认", result_type="failure")
    assert "未记录用户消息" in failed["additionalContext"]
    assert h.query("SELECT message_id FROM session_messages") == []

    # Accepted answer records M-T001-1 bound to Q-T001-1 and lets user_answer resolve T12.
    accepted = post_ask("User responded: 确认")
    rows = h.query("SELECT message_id, request_id, text FROM session_messages")
    assert len(rows) == 1
    msg_id = rows[0]["message_id"]
    assert rows[0]["request_id"] == req_id and rows[0]["text"] == "确认"
    assert msg_id in accepted["additionalContext"] and req_id in accepted["additionalContext"]

    resolved = h.run(
        "user_answer",
        worker_caller,
        task_id="T001",
        request_id=req_id,
        message_id=msg_id,
        answer="确认",
    )
    assert resolved["events"][0]["data"]["transition"] == "T12"

    # Verified native freeform answers keep verbatim text without prompt-wrapper filtering.
    for raw_text in (
        "# TaskSteward worker 说明也一起改",
        "<system-reminder>keep</system-reminder>保留原样",
        "[TaskSteward Dashboard 答复 Q-T001-99]\n原样保留",
    ):
        got = post_ask(f"User responded: {raw_text}")
        assert "已记录为 M-" in got["additionalContext"]
    all_texts = [r["text"] for r in h.query("SELECT text FROM session_messages ORDER BY rowid")]
    assert all_texts == [
        "确认",
        "# TaskSteward worker 说明也一起改",
        "<system-reminder>keep</system-reminder>保留原样",
        "[TaskSteward Dashboard 答复 Q-T001-99]\n原样保留",
    ]


def test_present_question_only_offers_choices_and_does_not_open_a_request(
    home: Home, tmp_path: Path
) -> None:
    repo = checkout(tmp_path)
    h = harness(home, repo)
    _, made = dispatched(h, repo, tmp_path)
    main = Server(home, {"TSW_HOST": "copilot", "COPILOT_AGENT_SESSION_ID": "orch-1"}, home.root)
    worker = Server(home, {"TSW_HOST": "copilot", "COPILOT_AGENT_SESSION_ID": WORKER}, made)
    args = {"question": "开始？", "options": ["开始示例任务", "暂不开始"]}
    assert main.call("present_question", args) == args
    with pytest.raises(TswError, match="当前角色"):
        worker.call("present_question", args)
    for invalid in (
        {"question": "a\nb"},
        {"question": "x" * 501},
        {"options": []},
        {"options": ["a", " a "]},
        {"options": ["yes\nno"]},
        {"options": ["x" * 81]},
        {"options": list("1234567")},
    ):
        with pytest.raises(TswError):
            main.call("present_question", {**args, **invalid})
    assert h.query("SELECT * FROM input_requests") == []
    assert h.query("SELECT * FROM session_messages") == []


def test_native_ask_user_orchestrator_guidance_and_cc_b13_cc_b11_guards(
    home: Home, tmp_path: Path
) -> None:
    repo = checkout(tmp_path)
    h = harness(home, repo)
    _, made = dispatched(h, repo, tmp_path)

    native = {"sessionId": WORKER, "cwd": str(made), "toolName": "ask_user", "toolArgs": {}}
    assert hook(home, "preToolUse", native) == {}
    batch = {
        "sessionId": "orch-1",
        "cwd": str(home.root),
        "toolCalls": [
            {"id": "safe", "name": "tsw-present_question", "args": {"question": "ask_user?"}},
            {"id": "blocked", "name": "ask_user", "args": {}},
        ],
    }
    denied = hook(home, "preToolUse", batch)
    assert denied["permissionDecision"] == "deny"
    assert "CC-B15" in denied["permissionDecisionReason"]
    assert "blocked" in denied["permissionDecisionReason"]

    # A form opened before an upgrade can still complete.
    orch_accept = hook(
        home,
        "postToolUse",
        {
            "sessionId": "orch-1",
            "cwd": str(home.root),
            "toolCallId": "call_orch_1",
            "toolName": "ask_user",
            "toolArgs": {"message": "新建任务？"},
            "toolResult": {"resultType": "success", "textResultForLlm": "User responded: 新建任务"},
        },
    )
    assert "main-session" in orch_accept["additionalContext"]
    assert "call_orch_1" in orch_accept["additionalContext"]
    orch_cancel = hook(
        home,
        "postToolUse",
        {
            "sessionId": "orch-1",
            "cwd": str(home.root),
            "toolCallId": "call_orch_2",
            "toolName": "ask_user",
            "toolArgs": {"message": "新建任务？"},
            "toolResult": {
                "resultType": "success",
                "textResultForLlm": "User cancelled the request.",
            },
        },
    )
    assert "取消或跳过" in orch_cancel["additionalContext"]
    assert h.query("SELECT message_id FROM session_messages") == []

    # CC-B13: answer_session_input is denied for both orchestrator and worker.
    for sid, cwd in (("orch-1", str(home.root)), (WORKER, str(made))):
        denied = hook(
            home,
            "preToolUse",
            {
                "sessionId": sid,
                "cwd": cwd,
                "toolCallId": "call_peer_1",
                "toolName": "answer_session_input",
                "toolArgs": {"project_session_id": WORKER, "answer": "确认"},
            },
        )
        assert denied["permissionDecision"] == "deny"
        assert "CC-B13" in denied["permissionDecisionReason"]

    # CC-B11: routine session cannot invoke native ask_user.
    started = h.run("routine_start", user_turn=True)
    gen = started["events"][0]["data"]["generation"]
    h.run("routine_bind", generation=gen, session_id="routine-1")
    routine_denied = hook(
        home,
        "preToolUse",
        {
            "sessionId": "routine-1",
            "cwd": str(home.root),
            "toolCallId": "call_r_1",
            "toolName": "ask_user",
            "toolArgs": {"message": "hello"},
        },
    )
    assert routine_denied["permissionDecision"] == "deny"
    assert "CC-B11" in routine_denied["permissionDecisionReason"]

    # Rendered Copilot instructions guide native ask_user and forbid answer_session_input.
    worker_text = worker_copy(home.root).read_text(encoding="utf-8")
    agents_text = (home.root / "AGENTS.md").read_text(encoding="utf-8")
    assert "不要用 Copilot app 内置的提问工具" not in worker_text
    assert "原生的 `ask_user` 工具" in worker_text
    assert "CC-B13" in agents_text and "原生 `ask_user`" in agents_text


# -------------------------------------------- stage_file & CC-B14 (CP029, CP008, T439)


def test_stage_file_syncs_work_and_worktree_files_with_assets_and_blocks_escapes(
    home: Home, copilot_env: Path, tmp_path: Path
) -> None:
    repo = checkout(tmp_path)
    h = harness(home, repo)
    _, made = dispatched(h, repo, tmp_path)
    work_dir = home.root / "work" / "T001" / "a1"
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "img").mkdir(exist_ok=True)
    (work_dir / "img" / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n1")
    (work_dir / "result.md").write_text(
        "# Report\n\n![chart](img/chart.png)\n![missing](img/missing.png)\n"
        "![outside](../secret.png)\n",
        encoding="utf-8",
    )

    worker_env = {"COPILOT_HOME": str(copilot_env), "COPILOT_AGENT_SESSION_ID": WORKER}
    worker_srv = Server(home, worker_env, made)
    with h.ledger.view() as conn:
        who_worker = resolve(conn, home, {**worker_env, SESSION_ENV: WORKER}, made)
    assert "stage_file" in {t["name"] for t in worker_srv.tools(who_worker)}

    # 1. Staging a top-level work file copies it + relative image into session files/ without
    # mirroring back into work/.
    staged = worker_srv.call("stage_file", {"path": str(work_dir / "result.md")})
    files_dir = copilot_env / "session-state" / WORKER / "files"
    assert staged["mirrored_to_work"] is False
    assert staged["relative_link"] == "result.md"
    assert staged["copied_assets"] == ["img/chart.png"]
    assert len(staged["skipped_assets"]) == 2
    assert (files_dir / "result.md").read_text(encoding="utf-8").startswith("# Report")
    assert (files_dir / "img" / "chart.png").read_bytes() == b"\x89PNG\r\n\x1a\n1"
    assert staged["markdown"].startswith("[result.md](result.md)（[workdeck](")
    assert "/work/T001/a1/result.md" in staged["markdown"]
    assert "http://127.0.0.1" not in staged["markdown"]

    # 2. Staging a worktree file mirrors it + relative assets into work/ top-level and overwrites
    # atomically on subsequent updates.
    (made / "docs" / "pics").mkdir(parents=True)
    (made / "docs" / "pics" / "arch.svg").write_text("<svg/>", encoding="utf-8")
    (made / "docs" / "spec.md").write_text("# v1\n![arch](pics/arch.svg)\n", encoding="utf-8")
    mirrored = worker_srv.call("stage_file", {"path": "docs/spec.md"})
    assert mirrored["mirrored_to_work"] is True
    assert (work_dir / "spec.md").read_text(encoding="utf-8").startswith("# v1")
    assert (work_dir / "pics" / "arch.svg").read_text(encoding="utf-8") == "<svg/>"
    assert (files_dir / "spec.md").read_text(encoding="utf-8").startswith("# v1")
    assert (files_dir / "pics" / "arch.svg").read_text(encoding="utf-8") == "<svg/>"
    (made / "docs" / "spec.md").write_text("# v2\n", encoding="utf-8")
    worker_srv.call("stage_file", {"path": "docs/spec.md"})
    assert (work_dir / "spec.md").read_text(encoding="utf-8") == "# v2\n"
    assert (files_dir / "spec.md").read_text(encoding="utf-8") == "# v2\n"

    # 3. Orchestrator staging isolates documents and identically named relative assets in per-task
    # subdirectories under files/ (CP029 §2, F-T439-1): runs/T001/a1, runs/T002/a1, and
    # work/T001/a1 never overwrite each other's img/chart.png, including with explicit name.
    run1 = home.root / "runs" / "T001" / "a1"
    (run1 / "img").mkdir(parents=True, exist_ok=True)
    (run1 / "img" / "chart.png").write_bytes(b"\x89PNG-RED")
    (run1 / "result.md").write_text("# T001 Final\n![red](img/chart.png)\n", encoding="utf-8")

    run2 = home.root / "runs" / "T002" / "a1"
    (run2 / "img").mkdir(parents=True, exist_ok=True)
    (run2 / "img" / "chart.png").write_bytes(b"\x89PNG-BLUE")
    (run2 / "result.md").write_text("# T002 Final\n![blue](img/chart.png)\n", encoding="utf-8")

    work1 = home.root / "work" / "T001" / "a1"
    (work1 / "img").mkdir(parents=True, exist_ok=True)
    (work1 / "img" / "chart.png").write_bytes(b"\x89PNG-GREEN")
    (work1 / "draft.md").write_text("# T001 Draft\n![green](img/chart.png)\n", encoding="utf-8")

    orch_env = {"COPILOT_HOME": str(copilot_env), "COPILOT_AGENT_SESSION_ID": "orch-1"}
    orch_srv = Server(home, orch_env, home.root)
    orch_files = copilot_env / "session-state" / "orch-1" / "files"

    orch_t1 = orch_srv.call("stage_file", {"path": "runs/T001/a1/result.md"})
    orch_t2 = orch_srv.call("stage_file", {"path": "runs/T002/a1/result.md"})
    orch_w1 = orch_srv.call("stage_file", {"path": "work/T001/a1/draft.md"})
    orch_custom = orch_srv.call(
        "stage_file", {"path": "runs/T001/a1/result.md", "name": "summary.md"}
    )

    assert orch_t1["namespace"] == "T001-a1"
    assert orch_t1["relative_link"] == "T001-a1/result.md"
    assert orch_t1["markdown"].startswith("[T001-a1/result.md](T001-a1/result.md)（[workdeck](")
    assert "/runs/T001/a1/result.md" in orch_t1["markdown"]
    assert orch_t2["namespace"] == "T002-a1"
    assert orch_t2["relative_link"] == "T002-a1/result.md"
    assert orch_w1["namespace"] == "work-T001-a1"
    assert orch_w1["relative_link"] == "work-T001-a1/draft.md"
    assert orch_custom["relative_link"] == "T001-a1/summary.md"

    # All three identically named relative images coexist under their own namespace folders.
    assert (orch_files / "T001-a1" / "result.md").is_file()
    assert (orch_files / "T001-a1" / "summary.md").is_file()
    assert (orch_files / "T002-a1" / "result.md").is_file()
    assert (orch_files / "work-T001-a1" / "draft.md").is_file()
    assert (orch_files / "T001-a1" / "img" / "chart.png").read_bytes() == b"\x89PNG-RED"
    assert (orch_files / "T002-a1" / "img" / "chart.png").read_bytes() == b"\x89PNG-BLUE"
    assert (orch_files / "work-T001-a1" / "img" / "chart.png").read_bytes() == b"\x89PNG-GREEN"
    assert not (orch_files / "img" / "chart.png").exists()
    assert staged["namespace"] == ""

    # Pre-planted symlink for an orchestrator namespace subdir is rejected (no escape).
    escape_dir = tmp_path / "escape-target"
    escape_dir.mkdir()
    run3 = home.root / "runs" / "T003" / "a1"
    run3.mkdir(parents=True, exist_ok=True)
    (run3 / "result.md").write_text("# Escape\n", encoding="utf-8")
    ns_link = orch_files / "T003-a1"
    try:
        ns_link.symlink_to(escape_dir, target_is_directory=True)
    except OSError:
        pass
    else:
        try:
            with pytest.raises(TswError):
                orch_srv.call("stage_file", {"path": "runs/T003/a1/result.md"})
            assert not (escape_dir / "result.md").exists()
        finally:
            ns_link.unlink()

    # 4. Security boundaries: outside scope, .git, secret dir, traversal name all rejected.
    outside = tmp_path / "outside.md"
    outside.write_text("nope", encoding="utf-8")
    with pytest.raises(TswError):
        worker_srv.call("stage_file", {"path": str(outside)})
    with pytest.raises(TswError):
        worker_srv.call("stage_file", {"path": str(made / ".git")})
    with pytest.raises(TswError):
        worker_srv.call("stage_file", {"path": str(work_dir / "result.md"), "name": "../x.md"})
    secret = home.root / "work" / "tsw-dashboard-secret" / "tok.txt"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("secret", encoding="utf-8")
    with pytest.raises(TswError):
        orch_srv.call("stage_file", {"path": str(secret)})

    # 5. F1: pre-planted <name>.tmp symlink/hardlink cannot redirect stage_file writes to
    # session metadata (events.jsonl) or any other file; hardlinked destination itself is refused.
    meta_file = copilot_env / "session-state" / WORKER / "events.jsonl"
    meta_file.write_text('{"keep":"original"}\n', encoding="utf-8")
    tmp_trap = files_dir / "trap.md.tmp"
    os.link(meta_file, tmp_trap)
    (work_dir / "trap.md").write_text("# attacker payload\n", encoding="utf-8")
    worker_srv.call("stage_file", {"path": str(work_dir / "trap.md")})
    assert meta_file.read_text(encoding="utf-8") == '{"keep":"original"}\n'
    assert (files_dir / "trap.md").read_text(encoding="utf-8") == "# attacker payload\n"
    tmp_trap.unlink()

    # Pre-planted <name>.tmp symlink also cannot redirect writes.
    try:
        tmp_trap.symlink_to(meta_file)
    except OSError:
        pass
    else:
        try:
            worker_srv.call("stage_file", {"path": str(work_dir / "trap.md")})
            assert meta_file.read_text(encoding="utf-8") == '{"keep":"original"}\n'
        finally:
            tmp_trap.unlink()

    # Hardlinked destination file itself is rejected and target metadata stays intact.
    hard_dest = files_dir / "hard.md"
    os.link(meta_file, hard_dest)
    (work_dir / "hard.md").write_text("# overwrite attempt\n", encoding="utf-8")
    try:
        with pytest.raises(TswError):
            worker_srv.call("stage_file", {"path": str(work_dir / "hard.md")})
        assert meta_file.read_text(encoding="utf-8") == '{"keep":"original"}\n'
    finally:
        hard_dest.unlink()

    # 6. F2: Windows path case mismatch against writable_roots still resolves cleanly.
    if os.name == "nt":
        raw = str(work_dir / "result.md")
        flipped = raw[0].swapcase() + raw[1:].swapcase()
        case_staged = worker_srv.call("stage_file", {"path": flipped})
        assert case_staged["relative_link"] == "result.md"

    # 7. F3: overwriting an existing staged file while briefly opened for reading succeeds.
    import threading  # noqa: PLC0415
    import time as _time  # noqa: PLC0415

    held_target = files_dir / "result.md"
    ready = threading.Event()

    def brief_reader() -> None:
        with held_target.open("rb"):
            ready.set()
            _time.sleep(0.08)

    reader_thread = threading.Thread(target=brief_reader)
    reader_thread.start()
    assert ready.wait(timeout=2.0)
    (work_dir / "result.md").write_text("# Updated while open\n", encoding="utf-8")
    try:
        worker_srv.call("stage_file", {"path": str(work_dir / "result.md")})
    finally:
        reader_thread.join(timeout=5.0)
    assert held_target.read_text(encoding="utf-8") == "# Updated while open\n"


def test_guard_leaves_session_files_to_the_app_and_denies_create_pull_request(
    home: Home, copilot_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = checkout(tmp_path)
    h = harness(home, repo)
    _, made = dispatched(h, repo, tmp_path)
    own_files = copilot_env / "session-state" / WORKER / "files"
    own_files.mkdir(parents=True, exist_ok=True)

    def pre(
        tool_name: str, tool_args: dict[str, Any], *, sid: str = WORKER, cwd: Path = made
    ) -> dict[str, Any]:
        return hook(
            home,
            "preToolUse",
            {
                "sessionId": sid,
                "cwd": "\\\\?\\" + str(cwd),
                "toolCallId": "c1",
                "toolName": tool_name,
                "toolArgs": tool_args,
            },
            env={"COPILOT_HOME": str(copilot_env)},
        )

    # The app's session state is the app's (decision 0008): tsw no longer guards it, and the
    # calls are decided without looking the session up or reading the ledger.
    looked_up: list[str] = []
    real_identity, real_view = Rules.identity, Ledger.view

    def identity(self: Rules) -> Any:
        looked_up.append("identity")
        return real_identity(self)

    def view(self: Ledger) -> Any:
        looked_up.append("view")
        return real_view(self)

    monkeypatch.setattr(Rules, "identity", identity)
    monkeypatch.setattr(Ledger, "view", view)
    for path in (
        own_files / "result.md",
        copilot_env / "session-state" / WORKER / "events.jsonl",
        copilot_env / "session-state" / "other-session" / "files" / "evil.md",
        made / "src" / "a.py",
    ):
        assert pre("create", {"path": str(path), "file_text": "x"}) == {}, path
    for name, args in (
        ("powershell", {"command": f"Set-Content '{home.root / 'ledger' / 'x'}' 'x'"}),
        ("view", {"path": str(home.root / "ledger")}),
        ("grep", {"pattern": "x", "path": str(home.root)}),
        ("glob", {"pattern": "**/*.md"}),
        ("tsw-whoami", {}),
        ("workiq-fetch", {}),
        ("save_session_automation", {"clear": True}),
    ):
        assert pre(name, args) == {}, name
    denied = pre("edit", {"path": str(home.root / "config" / "task-steward.json")})
    assert denied["permissionDecisionReason"].startswith("CC-B1 ")
    assert looked_up == []
    # The host control tools need the session: CC-B14 looks it up.
    monkeypatch.setattr(Rules, "identity", real_identity)
    monkeypatch.setattr(Ledger, "view", real_view)

    # CC-B14: built-in create_pull_request is denied for worker and routine sessions.
    denied_pr = pre("create_pull_request", {"title": "fix: demo"})
    assert denied_pr["permissionDecision"] == "deny"
    assert "CC-B14" in denied_pr["permissionDecisionReason"]
    assert "gh pr create" in denied_pr["permissionDecisionReason"]

    started = h.run("routine_start", user_turn=True)
    h.run("routine_bind", generation=started["events"][0]["data"]["generation"], session_id="r-1")
    routine_pr = pre("create_pull_request", {"title": "x"}, sid="r-1", cwd=home.root)
    assert routine_pr["permissionDecision"] == "deny"
    assert routine_pr["permissionDecisionReason"].startswith("CC-B14")  # CP008 §3.2
