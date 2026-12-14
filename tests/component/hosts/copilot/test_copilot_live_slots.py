"""copilot-e2e's two reusable folder slots (CP001 §7): reset, readiness, launcher and drive.

The Copilot app is the platform outside this repository: its command line is replaced by an
in-process stand-in (``FakeApp``) or a stand-in script, git and the file system are real.
"""

# The slot module is loaded from its file (tools/live/ is no package), so pyright sees it as
# Any and cannot type the callbacks handed to it.
# pyright: reportUnknownLambdaType=false

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tools import live, live_drive
from tsw.hosts.copilot import install

SLOTS_PY = live.LIVE / "hosts" / "copilot_slots.py"
FILES = {"calc.py": "def add(a, b):\n    return a + b\n", ".gitignore": "__pycache__/\n"}


def load() -> ModuleType:
    found = sys.modules.get("tsw_live_copilot_slots")
    if found is not None:
        return found
    spec = importlib.util.spec_from_file_location("tsw_live_copilot_slots", SLOTS_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["tsw_live_copilot_slots"] = module
    spec.loader.exec_module(module)
    return module


cs = load()


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *live.GIT_ID, *args], cwd=cwd, capture_output=True, text=True, check=True
    )
    return proc.stdout.strip()


def slots_at(tmp_path: Path) -> Any:
    slots = cs.Slots(tmp_path / "slots")
    slots.save({"created": "t"})
    return slots


# ---------------------------------------------------------------------- resetting the folders


def test_reset_repo_puts_the_slot_back_on_the_same_baseline(tmp_path: Path) -> None:
    slots = slots_at(tmp_path)
    first = cs.reset_repo(slots, FILES)
    repo = slots.repo
    assert git(repo, "rev-parse", "HEAD") == first["base"]
    assert git(repo, "show", "v2-probe:V2.md") == "v2 probe"
    assert git(repo, "rev-parse", "v2-probe^") == first["base"]
    assert git(repo, "rev-parse", "origin/main") == first["base"]
    # What a run leaves: work on main, a pushed branch, the app's refs, a tag, untracked files.
    (repo / "calc.py").write_text("changed\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "work")
    git(repo, "checkout", "-q", "-b", "t001-a1")
    git(repo, "push", "-q", "origin", "t001-a1")
    git(repo, "update-ref", "refs/copilot/session/x", "HEAD")
    git(repo, "tag", "v1")
    (repo / "__pycache__").mkdir()
    (repo / "__pycache__" / "calc.pyc").write_bytes(b"x")
    (repo / "notes.txt").write_text("left\n", encoding="utf-8")
    second = cs.reset_repo(slots, FILES)
    # The same objects again: the trusted project sees the same content (CP001 §7.1 item 6).
    assert second == first
    assert git(repo, "branch", "--format=%(refname:short)").split() == ["main", "v2-probe"]
    assert git(repo, "symbolic-ref", "--short", "HEAD") == "main"
    assert not git(repo, "for-each-ref", "refs/copilot", "refs/tags")
    assert not git(repo, "status", "--porcelain", "--ignored")
    assert (repo / "calc.py").read_text(encoding="utf-8") == FILES["calc.py"]
    heads = git(slots.origin, "for-each-ref", "--format=%(refname) %(objectname)")
    assert heads == f"refs/heads/main {first['base']}"
    assert git(repo, "rev-parse", "--abbrev-ref", "main@{upstream}") == "origin/main"


def test_reset_repo_refuses_a_worktree_an_earlier_session_still_has(tmp_path: Path) -> None:
    slots = slots_at(tmp_path)
    cs.reset_repo(slots, FILES)
    # The app's own pool of ready worktrees (detached, copilot-prewarm-*) is not a session's.
    prewarm = tmp_path / "copilot-worktrees" / "copilot-prewarm-curly-broccoli"
    git(slots.repo, "worktree", "add", "-q", "--detach", str(prewarm), "main")
    cs.reset_repo(slots, FILES)
    assert (prewarm / "calc.py").is_file()
    git(slots.repo, "worktree", "add", "-q", "-b", "w", str(tmp_path / "wt"))
    with pytest.raises(SystemExit, match="worktree"):
        cs.reset_repo(slots, FILES)
    assert (tmp_path / "wt" / "calc.py").is_file()  # nothing of it was removed


def test_empty_home_keeps_the_folder_and_only_in_a_registered_slot_root(tmp_path: Path) -> None:
    bare = cs.Slots(tmp_path / "not-slots")
    bare.home.mkdir(parents=True)
    (bare.home / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit, match=cs.STATE):
        cs.empty_home(bare)
    assert (bare.home / "keep.txt").is_file()
    slots = slots_at(tmp_path)
    (slots.home / "ledger" / "events").mkdir(parents=True)
    (slots.home / "ledger" / "events" / "0.jsonl").write_text("{}\n", encoding="utf-8")
    (slots.home / "tsw-home.json").write_text("{}", encoding="utf-8")
    (slots.home / "ro.txt").write_text("x", encoding="utf-8")
    (slots.home / "ro.txt").chmod(0o444)
    assert cs.empty_home(slots) == ["ledger", "ro.txt", "tsw-home.json"]
    assert slots.home.is_dir() and not list(slots.home.iterdir())


def test_slots_never_live_in_the_running_sessions_data_directory(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="数据目录"):
        cs.check_outside(tmp_path / "home" / "slots", str(tmp_path / "home"))
    cs.check_outside(tmp_path / "slots", str(tmp_path / "home"))
    assert cs.default_root({"TSW_LIVE_SLOTS": str(tmp_path / "s")}) == tmp_path / "s"
    assert cs.default_root({"LOCALAPPDATA": str(tmp_path)}) == (
        tmp_path / "tsw-live" / "copilot-slots"
    )


# ---------------------------------------------------------------------- the app, stood in for


class FakeApp:
    """The app as its command line shows it: projects, sessions (archived ones drop out of the
    list) and each session's status; ``on_send`` plays the launcher or a session's turn."""

    def __init__(self) -> None:
        self.project_list: list[dict[str, Any]] = []
        self.items: dict[str, dict[str, Any]] = {}
        self.sent: list[tuple[str, str]] = []
        self.answered: list[tuple[str, str]] = []
        self.on_send: dict[str, Any] = {}
        self.on_answer: dict[str, Any] = {}
        self.receipt: dict[str, Any] = {"state": "delivered"}

    def add(self, sid: str, **fields: Any) -> dict[str, Any]:
        item = {"id": sid, "type": "session", "activity": {"status": "idle"}, **fields}
        self.items[sid] = item
        return item

    def projects(self) -> list[dict[str, Any]]:
        return list(self.project_list)

    def sessions(self) -> list[dict[str, Any]]:
        return [dict(s) for s in self.items.values() if not s.get("archived")]

    def status(self, sid: str) -> dict[str, Any]:
        return dict(self.items.get(sid) or {})

    def send(self, sid: str, text: str) -> dict[str, Any]:
        self.sent.append((sid, text))
        hook = self.on_send.get(sid)
        if hook is not None:
            hook(text)
        return dict(self.receipt)

    def answer(self, sid: str, text: str) -> dict[str, Any]:
        self.answered.append((sid, text))
        hook = self.on_answer.get(sid)
        if hook is not None:
            hook(text)
        return dict(self.receipt)


def registered_slots(tmp_path: Path, app: FakeApp) -> Any:
    slots = slots_at(tmp_path)
    app.project_list = [
        {"id": "P-home", "container_kind": "folder", "main_repo_path": "\\\\?\\" + str(slots.home)},
        {"id": "P-repo", "container_kind": "repository", "main_repo_path": str(slots.repo)},
        {"id": "P-other", "container_kind": "folder", "main_repo_path": str(tmp_path / "x")},
    ]
    app.add("L", type="chat")
    slots.update(projects={"home": "P-home", "repo": "P-repo"}, launcher="L", trusted_at="t")
    return slots


def test_a_run_starts_only_on_the_slots_the_setup_registered(tmp_path: Path) -> None:
    app = FakeApp()
    slots = registered_slots(tmp_path, app)
    ready = cs.check_ready(app, slots)
    assert ready == {
        "projects": {"home": "P-home", "repo": "P-repo"},
        "launcher": "L",
        "leftovers": [],
    }
    # A session an earlier run left in a slot project is reported (its hooks name the same data
    # directory); a session of another project is not the slots' business.
    app.add("old-main", project_id="P-home")
    app.add("other", project_id="P-other")
    app.add("gone", project_id="P-repo", archived=True)
    assert cs.check_ready(app, slots)["leftovers"] == ["old-main"]
    app.items["L"]["archived"] = True
    with pytest.raises(SystemExit, match="启动器"):
        cs.check_ready(app, slots)
    app.items["L"]["archived"] = False
    app.project_list = app.project_list[1:]  # the user removed the home project
    with pytest.raises(SystemExit, match="slots setup"):
        cs.check_ready(app, slots)
    slots.update(trusted_at=None)
    with pytest.raises(SystemExit, match="还没有登记"):
        cs.check_ready(app, slots)


def test_the_launchers_work_is_read_back_from_the_app_not_taken_from_its_answer(
    tmp_path: Path,
) -> None:
    app = FakeApp()
    app.add("L", type="chat")
    text = cs.create_text("P-home", "run-main", "qq: 调用 whoami", worktree=False)
    assert "project_id 为 P-home" in text and "<prompt>qq: 调用 whoami</prompt>" in text
    assert "worktree" not in text
    assert 'workspace_type 为 "worktree"' in cs.create_text("P", "n", "p", worktree=True)
    app.on_send["L"] = lambda _text: app.add("S1", name="run-main", project_id="P-home")
    found = cs.ask_launcher(
        app,
        "L",
        text,
        lambda: cs.named_session(app, "run-main", "P-home"),
        timeout=5,
        poll=0,
        sleep=lambda _s: None,
    )
    assert found["id"] == "S1"
    # It answered but did nothing: the run stops instead of believing it.
    app.on_send["L"] = lambda _text: None
    with pytest.raises(SystemExit, match="没有做完"):
        cs.ask_launcher(
            app, "L", cs.archive_text(["S1"]), lambda: cs.all_archived(app, ["S1"]), timeout=0
        )
    app.receipt = {"state": "unknown", "detail": "?"}
    with pytest.raises(SystemExit, match="没有送达"):
        cs.ask_launcher(app, "L", text, lambda: True, timeout=0)


# ---------------------------------------------------------------------- drive


def rules() -> list[Any]:
    spec = live.scenario("copilot-e2e")
    return [live_drive.Rule.parse(r, {}) for r in spec["drive"]]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def drive(
    app: FakeApp, events: list[dict[str, Any]], tmp_path: Path, step: Any, timeout: float = 100
) -> tuple[int, list[dict[str, Any]]]:
    """Run the drive; ``step`` plays the sessions between two polls (it gets the poll count)."""
    clock = Clock()
    polls = {"n": 0}

    def sleep(_s: float) -> None:
        clock.now += 1
        polls["n"] += 1
        step(polls["n"])

    log = tmp_path / "drive.jsonl"
    code = cs.drive_loop(
        app,
        rules(),
        live.scenario("copilot-e2e")["done"],
        lambda: list(events),
        main="M",
        projects=["P-home", "P-repo"],
        log_path=log,
        timeout=timeout,
        poll=1,
        clock=clock,
        sleep=sleep,
        echo=lambda _t: None,
        stamp=lambda: "t",
    )
    return code, cs.read_log(log)


def ev(
    type_: str, task: str | None = None, actor: str | None = None, **data: Any
) -> dict[str, Any]:
    return {"type": type_, "task_id": task, "actor": {"session_id": actor}, "data": data}


def question(worker: str) -> dict[str, Any]:
    return ev(
        "input.escalated",
        "T001",
        worker,
        kind="in_session",
        session_ref=worker,
        request_id="Q-T001-1",
        question="multiply 的参数要不要支持 float？",
        options=["只要 int", "支持 float"],
    )


def test_drive_sends_the_scenarios_messages_in_order_as_the_ledger_moves(tmp_path: Path) -> None:
    """The whole copilot-e2e round: dispatch, answer in the worker, accept, the second task and
    archiving; a busy session gets its message at its next turn boundary."""
    app = FakeApp()
    app.add("M", project_id="P-home")
    events: list[dict[str, Any]] = [ev("controller.lease_acquired", actor="M")]
    texts: dict[str, str] = {r.id: r.text for r in rules()}

    def bind(task: str, session: str) -> None:
        app.add(session, project_id="P-repo")
        events.append(ev("attempt.bound", task, "M", session_ref=session))
        events.append(ev("attempt.delivery_confirmed", task, session))

    def step(_n: int) -> None:
        said = [t for _s, t in app.sent]
        if texts["dispatch-T001"] in said and "W1" not in app.items:
            bind("T001", "W1")
            events.append(question("W1"))
            app.items["M"]["activity"] = {"status": "busy"}  # the main session still at work
        elif "W1" in app.items and app.items["M"]["activity"]["status"] == "busy":
            app.items["M"]["activity"] = {"status": "idle"}
            app.items["W1"]["awaiting_user_input"] = True
        if app.answered and not any(e["type"] == "task.accepted" for e in events):
            events.append(ev("task.accepted", "T001", "M"))
        if texts["accept-T001"] in said and not any(
            e["type"] == "task.user_accepted" for e in events
        ):
            events.append(ev("task.user_accepted", "T001", "M"))
        if texts["dispatch-T002"] in said and "W2" not in app.items:
            bind("T002", "W2")
            events.append(ev("task.accepted", "T002", "M"))
        if texts["accept-T002"] in said and not any(
            e["type"] == "task.user_accepted" and e["task_id"] == "T002" for e in events
        ):
            events.append(ev("task.user_accepted", "T002", "M"))
            events.append(ev("attempt.session_updated", "T002", "M", outcome="renamed"))
        if texts["archive-on-accept"] in said and not any(
            e["type"] == "attempt.closed" for e in events
        ):
            for task in ("T001", "T002"):
                events.append(ev("attempt.closed", task, "M", disposition="archived"))

    code, log = drive(app, events, tmp_path, step)
    assert code == 0, log
    delivered = [r["rule"] for r in log if r.get("state") == "delivered"]
    assert delivered == [
        "dispatch-T001",
        "answer-T001",
        "accept-T001",
        "dispatch-T002",
        "accept-T002",
        "archive-on-accept",
    ]
    assert app.answered == [("W1", "只要 int")]
    assert all(session == "M" for session, _ in app.sent)
    assert log[-1]["state"] == "finished"
    assert not [r for r in log if r.get("state") == "needs-user"]


def test_drive_stops_when_a_session_waits_for_the_users_trust(tmp_path: Path) -> None:
    app = FakeApp()
    app.add("M", project_id="P-home")
    app.add("W1", project_id="P-repo", repository_trust={"requires_user_consent": True})
    events = [ev("attempt.bound", "T001", "M", session_ref="W1")]
    code, log = drive(app, events, tmp_path, lambda _n: None)
    assert code == 2
    assert log[-1]["state"] == "needs-user" and log[-1]["session"] == "W1"


def test_drive_never_sends_outside_the_slots_nor_again_after_an_unknown_delivery(
    tmp_path: Path,
) -> None:
    app = FakeApp()
    app.add("M", project_id="P-other")
    code, log = drive(app, [], tmp_path, lambda _n: None)
    assert code == 1 and not app.sent
    assert [r["state"] for r in log] == ["failed", "failed", "failed", "stopped"]
    assert "不属于本槽位" in log[0]["detail"]
    other = tmp_path / "again"
    other.mkdir()
    app.items["M"]["project_id"] = "P-home"
    app.receipt = {"state": "unknown", "detail": "没有收到投递回执"}
    code, log = drive(app, [], other, lambda _n: None)
    assert code == 1 and len(app.sent) == 1  # never sent a second time
    assert log[-1]["state"] == "stopped" and "不自动重发" in log[-1]["detail"]


def test_the_scenarios_drive_rules_name_its_tasks_and_known_events() -> None:
    spec = live.scenario("copilot-e2e")
    tasks = {t["task_id"] for t in spec["tasks"]}
    for rule in rules():
        assert rule.to == "main" or rule.to in tasks
        assert rule.tasks <= tasks
    assert {c["task"] for c in spec["done"]} == tasks
    assert all(c["data"] == {"disposition": "archived"} for c in spec["done"])


# ---------------------------------------------------------------------- the command line


STAND_IN = """
import json, sys
args = sys.argv[1:]
if args[:2] == ["session", "send"]:
    print({"ok": "Message sent to %s." % args[2], "other": "Queued."}[args[3]])
elif args[:2] == ["session", "status"]:
    print(json.dumps({"id": args[2], "archived": True, "activity": {"status": "idle"}}))
elif args[:2] == ["project", "list"]:
    print("not json")
else:
    sys.exit(3)
"""


def test_a_message_counts_as_delivered_only_on_the_apps_receipt(tmp_path: Path) -> None:
    script = tmp_path / "github.py"
    script.write_text(STAND_IN, encoding="utf-8")
    command = cs.github_command({cs.GITHUB_ENV: str(script)})
    assert command[-1] == str(script)
    app = cs.App(command)
    assert app.send("S1", "ok") == {"state": "delivered"}
    unknown = app.send("S1", "other")
    assert unknown["state"] == "unknown" and "Queued." in unknown["detail"]
    assert app.send("S1", "missing")["state"] == "failed"
    status = app.status("S1")
    assert cs.archived(status) and not cs.busy(status)
    with pytest.raises(SystemExit, match="不是 JSON"):
        app.projects()


def test_paths_trust_and_activity_as_the_app_reports_them(tmp_path: Path) -> None:
    assert cs.same_path("\\\\?\\" + str(tmp_path / "a"), tmp_path / "a")
    assert not cs.same_path("", tmp_path)
    assert cs.inside(str(tmp_path / "a" / "b"), tmp_path / "a")
    assert not cs.inside(str(tmp_path / "ab"), tmp_path / "a")
    assert cs.trust_pending({"repository_trust": {"requires_user_consent": True}})
    assert not cs.trust_pending({"repository_trust": {"requires_user_consent": False}})
    assert cs.trust_pending({"activity": {"status": "awaiting_repository_trust"}})
    assert not cs.trust_pending({"activity": {"status": "idle"}})
    assert cs.busy({"activity": {"status": "busy"}}) and not cs.busy({})
    assert cs.archived({"archived_at": "2026-12-07"}) and not cs.archived({"archived": False})
    events = [
        ev("attempt.bound", "T001", "M", session_ref="W1"),
        ev("attempt.bound", "T001", "M", session_ref="W2"),
    ]
    assert cs.drive_target("T001", events, "M") == "W2"
    assert cs.drive_target("main", events, "M") == "M"
    assert cs.drive_target("T002", events, "M") is None
    assert cs.bound_sessions(events) == ["W1", "W2"]
    assert json.loads(json.dumps(cs.launcher_text("a"))).startswith(cs.LAUNCHER_TAG)


# ---------------------------------------------------------------------- a slot run, prepared


def driver(monkeypatch: pytest.MonkeyPatch) -> Any:
    # The driver finds tools/live.py as the running script or loads its own copy: give it this
    # one, so the test's settings reach it.
    monkeypatch.setitem(sys.modules, "tsw_live_main", live)
    return live.driver("copilot")


def test_a_slot_run_resets_both_slots_and_uses_the_registered_repository_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drv = driver(monkeypatch)
    app = FakeApp()
    slots = registered_slots(tmp_path, app)
    slots.home.mkdir()
    (slots.home / "left-by-an-earlier-run.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(cs, "App", lambda *_a, **_k: app)
    monkeypatch.setattr(live, "committed_checkout", lambda: None)
    monkeypatch.setattr(drv, "_build_in_slot", lambda _live, _run: None)  # tested below
    monkeypatch.delenv("TSW_REPO", raising=False)
    monkeypatch.setenv("TSW_HOME", str(tmp_path / "real"))
    monkeypatch.setenv("COPILOT_AGENT_SESSION_ID", "outer-worker")
    monkeypatch.setenv("COPILOT_SESSION_CWD", str(tmp_path / "outer"))
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "outer-app"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "invalid")
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "invalid")
    monkeypatch.setenv("TSW_LIVE_RUNS", str(tmp_path / "runs"))
    args = argparse.Namespace(slots_dir=str(slots.root), archive_leftovers=False)
    first = drv._prepare_slots(args)
    monkeypatch.delenv("GIT_CONFIG_COUNT")
    monkeypatch.delenv("GIT_CONFIG_PARAMETERS")
    assert not (tmp_path / "outer-app").exists()
    child = live.clean_env(first, COPILOT_HOME="probe", CLAUDE_CODE_HOST_SESSION_ID="explicit")
    assert child["COPILOT_HOME"] == "probe" and child["CLAUDE_CODE_HOST_SESSION_ID"] == "explicit"
    assert "COPILOT_AGENT_SESSION_ID" not in child and "COPILOT_SESSION_CWD" not in child
    assert first.dir.parent == slots.runs and first.home == slots.home
    manifest = first.manifest()
    assert manifest["slots"] == str(slots.root) and manifest["launcher"] == "L"
    assert manifest["projects"] == {"home": "P-home", "repo": "P-repo"}
    assert slots.state()["current"] == first.id
    assert not (slots.home / "left-by-an-earlier-run.txt").exists()
    config = json.loads((slots.home / "config" / "task-steward.json").read_text(encoding="utf-8"))
    repository = config["repositories"]["copilot-repo"]
    assert repository["host_project"] == "P-repo" and repository["path"] == str(slots.repo)
    registered = [e["task_id"] for e in live.events(first) if e["type"] == "task.registered"]
    assert registered == ["T001", "T002"]
    base = git(slots.repo, "rev-parse", "main")
    assert cs.owner(slots) == first.id
    with pytest.raises(SystemExit, match=f"正由运行 {first.id}"):
        drv._prepare_slots(args)  # one run at a time, until the first one finished
    step = argparse.Namespace(run_id=first.id, slots_dir=str(slots.root), start_minutes=0)
    drv.finish(step)
    assert cs.owner(slots) is None
    assert (first.dir / "archive" / "ledger").is_dir()
    # A session an earlier run left behind stops the next run until the launcher archived it.
    app.add("old-main", project_id="P-home")
    with pytest.raises(SystemExit, match="old-main"):
        drv._prepare_slots(args)

    def archive(text: str) -> None:
        assert "old-main" in text
        app.items["old-main"]["archived"] = True

    app.on_send["L"] = archive
    monkeypatch.setattr(cs, "wait_for", lambda check, *_a, **_k: check())
    second = drv._prepare_slots(
        argparse.Namespace(slots_dir=str(slots.root), archive_leftovers=True)
    )
    assert second.id != first.id and slots.state()["current"] == second.id
    assert [e["type"] for e in live.events(second)].count("task.registered") == 2
    assert git(slots.repo, "rev-parse", "main") == base
    # The first run is done: it no longer changes the slots (it would archive the second run's
    # sessions or move its build), though it can still be read.
    with pytest.raises(SystemExit, match="不是槽位当前的运行"):
        drv.finish(step)
    with pytest.raises(SystemExit, match="不是槽位当前的运行"):
        drv.wire(argparse.Namespace(run_id=first.id, yes=True, slots_dir=str(slots.root)))
    assert cs.owner(slots) == second.id
    # The first run is still found by its ID, in the slots' runs directory.
    monkeypatch.setenv("TSW_LIVE_RUNS", str(tmp_path / "runs"))
    assert drv.open_run(first.id, slots.root).dir == first.dir


def test_the_slot_build_moves_to_head_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The build keeps its path (so the wiring is the same in every run) and follows HEAD."""
    drv = driver(monkeypatch)
    repo = tmp_path / "product"
    repo.mkdir()
    git(repo, "init", "-q", "--initial-branch=main")
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "one")
    monkeypatch.setattr(live, "ROOT", repo)
    monkeypatch.setenv("TSW_LIVE_RUNS", str(tmp_path / "runs"))
    monkeypatch.delenv("TSW_HOME", raising=False)
    slots = slots_at(tmp_path)
    run = live.Run.create("copilot-e2e")
    drv._point(run, slots)
    drv._build_in_slot(live, run)
    assert git(slots.build, "rev-parse", "HEAD") == git(repo, "rev-parse", "HEAD")
    (slots.build / "stray.pyc").write_bytes(b"x")
    (repo / "a.txt").write_text("2\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "two")
    later = live.Run.create("copilot-e2e")
    drv._point(later, slots)
    drv._build_in_slot(live, later)
    assert git(slots.build, "rev-parse", "HEAD") == git(repo, "rev-parse", "HEAD")
    assert not (slots.build / "stray.pyc").exists()
    assert later.manifest()["build"]["path"] == str(slots.build)


def test_a_finished_slot_run_reads_its_copied_ledger_but_unwires_the_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After ``finish`` copied the ledger, the run reads the copy; the wiring still names the
    slot's ``home`` and is taken out by that (a run once kept its wiring for comparing the copy)."""
    drv = driver(monkeypatch)
    slots = slots_at(tmp_path)
    monkeypatch.setenv("TSW_LIVE_RUNS", str(tmp_path / "elsewhere"))
    monkeypatch.delenv("TSW_HOME", raising=False)
    monkeypatch.setenv("TSW_LIVE_RUNS", str(slots.runs))
    run = live.Run.create("copilot-e2e")
    manifest = run.manifest()
    manifest["slots"] = str(slots.root)
    run.save(manifest)
    monkeypatch.setenv("TSW_LIVE_RUNS", str(tmp_path / "elsewhere"))
    assert drv.open_run(run.id, slots.root).home == slots.home
    (run.dir / "archive" / "ledger").mkdir(parents=True)
    opened = drv.open_run(run.id, slots.root)
    assert opened.home == run.dir / "archive"
    assert drv._wired_home(opened) == slots.home


def test_finish_unwires_and_keeps_the_ledger_even_when_the_launcher_does_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wiring is per user: a launcher that never archives, or an app that went away, must
    not leave every Copilot session wired to the slot (review of T420, finding F1)."""
    drv = driver(monkeypatch)
    app = FakeApp()
    slots = registered_slots(tmp_path, app)
    (slots.home / "ledger" / "events").mkdir(parents=True)
    (slots.home / "ledger" / "events" / "0.jsonl").write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(cs, "App", lambda *_a, **_k: app)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))  # never the user's ~/.copilot
    monkeypatch.delenv("TSW_HOME", raising=False)
    monkeypatch.setenv("TSW_LIVE_RUNS", str(slots.runs))
    run = live.Run.create("copilot-e2e")
    manifest = run.manifest()
    manifest.update(slots=str(slots.root), projects={"home": "P-home", "repo": "P-repo"})
    manifest["launcher"] = "L"
    run.save(manifest)
    slots.update(current=run.id)
    cs.acquire(slots, run.id)
    drv._point(run, slots)
    drv.wire(argparse.Namespace(run_id=run.id, yes=True, slots_dir=str(slots.root)))
    hooks = tmp_path / "copilot" / "hooks" / "task-steward.json"
    env = {"COPILOT_HOME": str(tmp_path / "copilot")}
    assert install.wired_for(env, slots.home) == {"hooks": True, "mcp": True}
    app.add("main", project_id="P-home")  # left, and the launcher will not archive it
    monkeypatch.setattr(cs, "wait_for", lambda *_a, **_k: None)
    step = argparse.Namespace(run_id=run.id, slots_dir=str(slots.root), start_minutes=0)
    with pytest.raises(SystemExit, match="没有做完"):
        drv.finish(step)
    assert not hooks.exists()
    mcp = json.loads((tmp_path / "copilot" / "mcp-config.json").read_text(encoding="utf-8"))
    assert "tsw" not in mcp.get("mcpServers", {})
    assert (run.dir / "archive" / "ledger" / "events" / "0.jsonl").is_file()
    assert cs.owner(slots) is None


def test_a_deleted_launcher_or_session_reads_as_gone(tmp_path: Path) -> None:
    script = tmp_path / "github.py"
    script.write_text(
        "import sys\n"
        "if sys.argv[3] == 'down':\n"
        "    print('could not reach the app', file=sys.stderr)\n"
        "else:\n"
        "    print('Session %s not found' % sys.argv[3])\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    app = cs.App(cs.github_command({cs.GITHUB_ENV: str(script)}))
    status = app.status("deleted")
    assert status == {} and cs.gone(status) and not cs.archived(status)
    # Any other failure is not a deleted session: never read as archived (review of PR 142).
    with pytest.raises(SystemExit, match="could not reach the app"):
        app.status("down")
    assert cs.gone({"archived": True}) and not cs.gone({"id": "S"})
    assert cs.check_target(status, ["P"]) == "App 中没有这个会话"
    fake = FakeApp()
    slots = registered_slots(tmp_path, fake)
    del fake.items["L"]  # the user deleted the launcher chat
    with pytest.raises(SystemExit, match="启动器"):
        cs.check_ready(fake, slots)
    assert cs.all_archived(fake, ["L"])


def test_setup_never_takes_an_existing_folder_for_the_slot_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drv = driver(monkeypatch)
    root = tmp_path / "work"
    (root / "repo").mkdir(parents=True)
    git(root / "repo", "init", "-q", "--initial-branch=main")
    (root / "repo" / "mine.txt").write_text("keep\n", encoding="utf-8")
    monkeypatch.delenv("TSW_HOME", raising=False)
    monkeypatch.setattr(cs, "App", lambda *_a, **_k: pytest.fail("the app is never asked"))
    args = argparse.Namespace(slots_dir=str(root), timeout_minutes=0)
    with pytest.raises(SystemExit, match="不是空目录"):
        drv.slots_setup(args)
    assert not (root / cs.STATE).exists()
    assert (root / "repo" / "mine.txt").read_text(encoding="utf-8") == "keep\n"
    # A relative TSW_LIVE_SLOTS is made absolute once, so git never sees two different roots.
    monkeypatch.chdir(tmp_path)
    assert cs.default_root({"TSW_LIVE_SLOTS": "rel/slots"}) == (tmp_path / "rel" / "slots")


def test_run_keeps_a_failed_run_when_asked_even_if_a_step_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drv = driver(monkeypatch)
    finished: list[str] = []
    fake = argparse.Namespace(id="R1", dir=tmp_path)
    monkeypatch.setattr(drv, "_prepare_slots", lambda _a: fake)
    monkeypatch.setattr(drv, "probe", lambda _a: 0)
    monkeypatch.setattr(drv, "wire", lambda _a: 0)
    monkeypatch.setattr(drv, "start", lambda _a: 0)

    def boom(_a: argparse.Namespace) -> int:
        raise TimeoutError("github session status timed out")

    monkeypatch.setattr(drv, "drive", boom)
    monkeypatch.setattr(drv, "finish", lambda a: finished.append(a.run_id) or 0)
    for keep, expected in ((True, []), (False, ["R1"])):
        finished.clear()
        args = argparse.Namespace(yes=True, keep=keep)
        with pytest.raises(TimeoutError):
            drv.run_all(args)
        assert finished == expected


def test_drive_loop_answers_native_form_when_worker_is_busy_awaiting_input(
    tmp_path: Path,
) -> None:
    app = FakeApp()
    app.add("main-1", project_id="P-home")
    app.add(
        "worker-1",
        project_id="P-repo",
        activity={"status": "busy"},
        awaiting_user_input=True,
    )
    events: list[dict[str, Any]] = [
        {"type": "attempt.bound", "task_id": "T001", "data": {"session_ref": "worker-1"}},
        question("worker-1"),
    ]

    def resolve_form(text: str) -> None:
        app.items["worker-1"]["awaiting_user_input"] = False
        app.items["worker-1"]["activity"] = {"status": "idle"}
        events.append({"type": "input.resolved", "task_id": "T001", "data": {"answer": text}})

    app.on_answer["worker-1"] = resolve_form
    rules = [
        live_drive.Rule.parse(
            {
                "id": "answer-T001",
                "to": "T001",
                "text": "只要 int",
                "after": [{"event": "input.escalated", "task": "T001"}],
            },
            {},
        )
    ]
    code = cs.drive_loop(
        app,
        rules,
        [{"event": "input.resolved", "task_id": "T001"}],
        lambda: list(events),
        main="main-1",
        projects=["P-home", "P-repo"],
        log_path=tmp_path / "drive.jsonl",
        timeout=30,
        poll=0,
        sleep=lambda _s: None,
        echo=lambda _m: None,
    )
    assert code == 0
    assert app.answered == [("worker-1", "只要 int")]
    assert app.sent == []


def test_drive_never_fills_an_unexpected_form(tmp_path: Path) -> None:
    app = FakeApp()
    app.add("M", project_id="P-home", awaiting_user_input=True)
    code, log = drive(app, [], tmp_path, lambda _n: None)
    assert code == 2 and log[-1]["state"] == "needs-user"
    assert not app.answered and not app.sent


def test_native_answer_needs_the_same_form_worker_and_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    drv = driver(monkeypatch)
    request, message = "Q-T001-1", "M-T001-2"
    recorded = ev(
        "input.session_message",
        "T001",
        "W",
        session_ref="W",
        request_id=request,
        message_id=message,
        text="只要 int",
    )
    recorded["actor"]["via"] = "postToolUse"
    source = {"channel": "in-session", "message_ref": message}
    resolved = ev(
        "input.resolved", "T001", "W", request_id=request, source_kind="user", source=source
    )
    events = [ev("attempt.bound", "T001", "M", session_ref="W"), question("W"), recorded, resolved]
    for seq, event in enumerate(events):
        event["sequence"] = seq
    log = [
        {
            "rule": "answer-T001",
            "via": "answer",
            "session": "W",
            "request": request,
            "state": "delivered",
        }
    ]
    assert drv.native_answer(live, events, log)
    assert not drv.native_answer(live, events, [])
    for obj, key, value in [
        (recorded["actor"], "via", "userPromptSubmitted"),
        (recorded["data"], "session_ref", "other"),
        (recorded["data"], "request_id", "Q-T001-2"),
        (source, "message_ref", "M-T001-3"),
        (log[0], "via", "send"),
        (resolved, "sequence", 1),
    ]:
        with monkeypatch.context() as patch:
            patch.setitem(obj, key, value)
            assert not drv.native_answer(live, events, log)


def test_discard_keeps_probe_manifest_until_deletion_is_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TSW_LIVE_RUNS", str(tmp_path))
    run = live.Run.create("copilot-e2e")
    args = argparse.Namespace(run_id=run.id)
    run.record("copilot-probe", "probe-1", main="M", worker="W")
    run.record("copilot-probe", "probe-2", state="removed")
    with pytest.raises(SystemExit, match=r"probe-1/app.*main=M worker=W.*removed"):
        live.discard(args)
    assert live.unresolved(run)[0]["worker"] == "W"
    run.record("copilot-probe", "probe-1", state="removed")
    assert live.discard(args) == 0
    assert not run.dir.exists()


def test_verify_requires_probe_for_this_run_and_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drv = driver(monkeypatch)
    monkeypatch.setenv("TSW_LIVE_RUNS", str(tmp_path))
    run = live.Run.create("copilot-e2e")
    args = argparse.Namespace(run_id=run.id)

    def verified() -> dict[str, Any]:
        drv.verify(args)
        return live.read_json(run.dir / "result.json")["checks"]

    assert not verified()["P1"]
    evidence = {
        "runId": run.id,
        "head": run.manifest()["productHead"],
        "checks": {"P1": True, "P2": False, "P3": True},
    }
    path = run.dir / "probe.json"
    path.write_text(json.dumps(evidence), encoding="utf-8")
    checks = verified()
    assert checks["P1"] and not checks["P2"] and checks["P3"]
    run.record("build", "rebuild", state="created", ref="new")
    assert not verified()["P3"]
