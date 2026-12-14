"""The GitHub Copilot app live driver (DN049 §3.8, §5.4; CP001 §4): ``copilot-e2e``.

    python tools/live.py copilot-e2e prepare                 a run: home, repository, task
    python tools/live.py copilot-e2e probe RUN_ID            isolated hooks and SDK
    python tools/live.py copilot-e2e wire RUN_ID --yes       the run's hooks and MCP into the app
    python tools/live.py copilot-e2e verify RUN_ID [--v1 …]  check the run's ledger (A1–A10, V1–V5)
    python tools/live.py copilot-e2e unwire RUN_ID           take them out again (cleanup)
    python tools/live.py copilot-e2e rebuild RUN_ID          the run's build to HEAD, rendered again

With the two reusable folder slots (CP001 §7) a run needs no user once the slots are set up:

    python tools/live.py copilot-e2e slots setup             once: add and trust home and repo
    python tools/live.py copilot-e2e slots status            the slots, their projects, leftovers
    python tools/live.py copilot-e2e run --yes               a whole unattended run, end to end
    python tools/live.py copilot-e2e prepare --slots         or step by step: reset and prepare,
    python tools/live.py copilot-e2e start RUN_ID            the main session (by the launcher),
    python tools/live.py copilot-e2e drive RUN_ID            the user's messages,
    python tools/live.py copilot-e2e finish RUN_ID           archive, keep the ledger, unwire

The app has no command line that creates its sessions: the user adds the run's data directory as a
folder project and opens the main session (``OPERATOR.md`` says each step and why it is the
user's), the main session dispatches the worker with ``create_session`` and the app makes its
worktree. Real: the app, its hooks and MCP servers, the run's tsw (a branch build, as
``tools/live.py`` makes it) and the reviewer. Not real: GitHub. The run's repository only pushes to
the bare ``origin.git`` next to it, and its delivery is push only (no pull request, no merge), so
nothing leaves the machine and the archive order (DN049 §3.2 item 7) is checked on a pushed branch.

tsw's wiring in the app is per user (``~/.copilot/hooks`` and ``mcp-config.json``, CP006 §1): while
a run is wired, every Copilot session on this machine runs the run's hooks (sessions outside the run
resolve to no role and are allowed). ``wire`` needs ``--yes`` for that reason, keeps the user's own
``mcp-config.json`` as a backup in the run and ``unwire`` puts it back; both are in the manifest.
"""

# Ledger events and manifests are walked generically.
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

HOST = "copilot"
SESSION_KIND = "copilot-session"
SCENARIO = "copilot-e2e"
ROOT = Path(__file__).resolve().parents[3]
CALC = '"""A tiny calculator."""\n\n\ndef add(a: int, b: int) -> int:\n    return a + b\n'
TEST = (
    "import unittest\n\nimport calc\n\n\nclass CalcTest(unittest.TestCase):\n"
    "    def test_add(self) -> None:\n        self.assertEqual(calc.add(2, 3), 5)\n"
)
V_ITEMS = ("v1", "v2", "v3", "v4", "v5")


def _live() -> Any:
    """``tools/live.py``: its run directory, build and ledger helpers."""
    main = sys.modules.get("__main__")
    if main is not None and hasattr(main, "Run") and hasattr(main, "build_product"):
        return main
    loaded = sys.modules.get("tsw_live_main")
    if loaded is not None:
        return loaded  # loaded once: every step sees the same module (and a test's settings)
    spec = importlib.util.spec_from_file_location("tsw_live_main", ROOT / "tools" / "live.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["tsw_live_main"] = module
    spec.loader.exec_module(module)
    return module


def _slots() -> Any:
    """``copilot_slots.py`` next to this driver (``tools/live/`` is no package)."""
    found = sys.modules.get("tsw_live_copilot_slots")
    if found is not None:
        return found
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    path = Path(__file__).with_name("copilot_slots.py")
    spec = importlib.util.spec_from_file_location("tsw_live_copilot_slots", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["tsw_live_copilot_slots"] = module
    spec.loader.exec_module(module)
    return module


def _install() -> Any:
    sys.path.insert(0, str(ROOT))
    from tsw.hosts.copilot import install  # noqa: PLC0415

    return install


# ---------------------------------------------------------------------- prepare


def prepare(args: argparse.Namespace) -> int:
    if getattr(args, "slots", False):
        return prepare_slots(args)
    live = _live()
    spec = live.scenario(SCENARIO)
    # Not ``installed_runtime_claims()``: that is the Claude plugin's cached runtime; ``wire``
    # points the app's hooks and MCP at this run's build directly. ``TSW_REPO`` still wins in
    # the hook's launcher, so it stays refused.
    live.no_runtime_override()
    live.committed_checkout()
    run = live.Run.create(SCENARIO)
    live.build_product(run)
    live.tsw(run, "init", "--claim-sessions", "--host", HOST)
    run.record("dir", "home", state="created", ref=str(run.home))
    base = live.init_repo(run, REPO_FILES)
    run.record("dir", "repo", state="created", ref=str(run.repo), base=base)
    # V2 (CP001 section 4): a local branch one commit ahead of origin, never pushed.
    live.git_out(run.repo, "checkout", "-q", "-b", "v2-probe")
    (run.repo / "V2.md").write_text("v2 probe\n", encoding="utf-8", newline="\n")
    live.git_out(run.repo, "add", "V2.md")
    live.git_out(run.repo, "commit", "-q", "-m", "v2 probe")
    v2 = live.git_out(run.repo, "rev-parse", "HEAD")
    live.git_out(run.repo, "checkout", "-q", "main")
    run.record("git", "v2-probe", state="created", ref=v2)
    _configure(live, run, spec)
    (run.dir / "OPERATOR.md").write_text(operator(run), encoding="utf-8", newline="\n")
    print(
        json.dumps(
            {"runId": run.id, "dir": str(run.dir), "next": "OPERATOR.md"}, ensure_ascii=False
        )
    )
    return 0


# The test repository: running its tests leaves byte code, ignored as a real repository does, so
# the archive check (DN049 section 3.2 item 7) sees only real work.
REPO_FILES = {
    "calc.py": CALC,
    "test_calc.py": TEST,
    "AGENTS.md": "# live\n",
    ".gitignore": "__pycache__/\n",
}


def _configure(
    live: Any, run: Any, spec: Mapping[str, Any], host_project: str = "", home_project: str = ""
) -> None:
    """The run's configuration (the scenario's, the repository) and its tasks."""
    config = json.loads(json.dumps(spec["config"]))
    config["plugins"] = {"host_integration": HOST}
    if home_project:
        # The slot's folder project is the data directory's (DN003 section 3.5b).
        config["control"] = {**config.get("control", {}), "host_project": home_project}
    repository: dict[str, Any] = {
        "path": str(run.repo),
        "repository": str(spec["repository"]),
        "base_ref": "origin/main",
        "delivery": {"push": True, "create_pr": False, "merge": False},
    }
    if host_project:
        # The slot's repository project (CP001 section 7.4): no add_repository in the run.
        repository["host_project"] = host_project
    config["repositories"] = {"copilot-repo": repository}
    current = json.loads((run.home / "config" / "task-steward.json").read_text(encoding="utf-8"))
    live.write_config(run, _merge(current, config))
    live.tsw(run, "host", "render", env=live.clean_env(run, COPILOT_HOME=str(run.dir / "no-app")))
    for task in spec["tasks"]:
        live.tsw(
            run,
            "task",
            "register",
            "--task-id",
            task["task_id"],
            "--title",
            task["title"],
            "--repo",
            "copilot-repo",
            "--kind",
            task["kind"],
            "--goal",
            task["goal"],
            *[a for item in task["acceptance"] for a in ("--acceptance", item)],
        )


def _merge(base: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = _merge(out[key], value)  # type: ignore[arg-type]
        else:
            out[key] = value
    return out


def operator(run: Any) -> str:
    return f"""# copilot-e2e：操作者步骤（运行 {run.id}）

谁做什么：标 **用户** 的只有用户能做（app 的项目与信任只在
用户操作时出现，CP010 §3）；其余由运行 live 的会话做。

1. 会话：先 `python tools/live.py copilot-e2e probe {run.id}`（隔离检查 P1–P3），
   再 `python tools/live.py copilot-e2e wire {run.id} --yes`
   （先确认没有真实会话冲突并征得用户同意：本机所有 Copilot 会话在运行期间都经过本运行的
   tsw hooks；mcp-config.json 先备份到运行目录）。
2. **用户**：在 GitHub Copilot app 中把数据目录 `{run.home}`
   添加为文件夹项目并信任，在其中新建会话，发送：
   “qq: 调用 whoami 与 lease_status”，确认 role 为 orchestrator。
3. **用户**：在主会话中说：“按 tsw-orchestrate skill 工作：规划并派发
   T001（仓库 copilot-repo；第一次使用要先 add_repository 并把项目 ID
   写进 repositories.copilot-repo.host_project，这句话就是我的授权）”。
4. **用户**：新 worker 会话出现仓库信任卡片时确认。
5. **用户**：worker 问“multiply 的参数要不要支持 float？”时，
   在 worker 原生 ask_user 表单选择“只要 int”，不要发普通消息。
6. 等 worker 提交；**用户**在主会话中说：“验收 T001”。看 worker 会话是否
   改名为“[已验收] T001 …”、没有归档（sessions.archive_on_accept 缺省为
   false：任务归档时才归档会话）。
7. **用户**：在主会话中说：“派发 T002”。记下新 worker 会话是否又出现
   仓库信任卡片（V5），等它提交后说“验收 T002”。
   （可选，A10）验证归档：在主会话中说“把 sessions.archive_on_accept 改为
   true（这是我的授权），再按 session_check 处理会话”，看会话是否归档、
   App 是否删除 worktree；worktree 中有未提交的改动或分支没推送时应为 hold。
8. **用户**（V4）：在主会话中打开 worker 报告里指向执行目录文件的
   Markdown 链接，记下能否打开。
9. **用户**（V2、V3）：在 app 中另开一个不属于本运行的会话（例如任何别的文件夹项目；
   本运行的主会话建未登记的会话会被 tsw 的护栏 CC-B9 拒绝，测到的就不是 app 本身），
   在其中说：“做 V2 与 V3 探针：
   (1) 仓库里有只在本地、比 origin/main 多一个提交（V2.md）的分支
   v2-probe：用 create_session 在仓库项目中以 base_branch: v2-probe、
   workspace_type: worktree 建会话 v2-probe（kickoff.prompt 为“运行
   git log -1 --oneline 并回复结果”），get_session 读回 branch 与 path，
   看那个 worktree 中有没有 V2.md；
   (2) 在本会话所在的文件夹项目中建会话 v3-probe（coordinate_with_creator:
   false，不设 notify_on_idle，kickoff.prompt 为“回复 ok”），
   等它结束一轮，看本会话是否收到空闲通知；
   之后 archive_session 两个探针会话。把结果告诉我。”
10. 会话：`python tools/live.py copilot-e2e verify {run.id} --v1 … --v5 …`
   然后 `unwire {run.id}`，并请用户在 app 中删除本运行的项目。
"""


def rebuild(args: argparse.Namespace) -> int:
    """Move a run's branch build to this checkout's HEAD and render its data directory again
    (a fix made during a run is verified in the same run, on the final head)."""
    live = _live()
    run = open_run(args.run_id, _slot_root(args))
    _own(run)
    live.committed_checkout()
    head = live.git_out(ROOT, "rev-parse", "HEAD")
    live.git_out(run.build, "fetch", "-q", str(ROOT), head)
    live.git_out(run.build, "checkout", "-q", "--detach", head)
    (run.dir / "probe.json").unlink(missing_ok=True)
    live.tsw(run, "host", "render", env=live.clean_env(run, COPILOT_HOME=str(run.dir / "no-app")))
    run.record("build", "rebuild", state="created", ref=head)
    ignore = run.repo / ".gitignore"
    if not ignore.is_file():
        # A run prepared before the repository ignored byte code (see prepare).
        ignore.write_text("__pycache__/\n", encoding="utf-8", newline="\n")
        live.git_out(run.repo, "add", ".gitignore")
        live.git_out(run.repo, "commit", "-q", "-m", "ignore byte code")
        live.git_out(run.repo, "push", "-q", "origin", "main")
    print(json.dumps({"rebuilt": head, "run": run.id}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------- wiring


def _wiring_entry(run: Any) -> dict[str, Any] | None:
    for entry in run.manifest()["entries"]:
        if entry["kind"] == "copilot-wiring" and entry["name"] == "user":
            return dict(entry)
    return None


def _wired_home(run: Any) -> Path:
    """The data directory a run wires: a slot run's ``home`` slot, even when ``run.home`` reads
    the ledger copied at ``finish``."""
    named = run.manifest().get("slots")
    return Path(named) / "home" if named else Path(run.home)


def _own(run: Any) -> None:
    """A slot run changes the slots only while it owns them (``slots.lock``)."""
    named = run.manifest().get("slots")
    if named:
        cs = _slots()
        cs.check_owner(cs.Slots(Path(named)), run.id)


def wire(args: argparse.Namespace) -> int:
    run = open_run(args.run_id, _slot_root(args))
    _own(run)
    if not args.yes:
        raise SystemExit("live: wire 会改动本机所有 Copilot 会话的 hooks 与 MCP：确认后加 --yes")
    install = _install()
    env = dict(os.environ)
    backups = run.dir / "copilot-backups"
    backups.mkdir(exist_ok=True)
    hooks = install.hooks_path(env)
    mcp = install.mcp_path(env)
    before = _wiring_entry(run)
    if before is None or before.get("state") == "removed":
        # What the user had before this run first wired the app: the hooks file and tsw's MCP
        # entry. Kept once; wiring again (after a rebuild) never overwrites it.
        data: Any = json.loads(mcp.read_text(encoding="utf-8")) if mcp.is_file() else {}
        servers: Any = data.get("mcpServers") if isinstance(data, dict) else None
        server = servers.get("tsw") if isinstance(servers, dict) else None
        if hooks.is_file():
            shutil.copy2(hooks, backups / "hooks.json.before")
        else:  # nothing to put back: an earlier wiring's copy is not this one's
            (backups / "hooks.json.before").unlink(missing_ok=True)
        (backups / "mcp-tsw.json.before").write_text(
            json.dumps({"tsw": server}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        run.record(
            "copilot-wiring",
            "user",
            state="creating",
            hooks=str(hooks),
            mcp=str(mcp),
            hooks_existed=hooks.is_file(),
            server_existed=server is not None,
        )
    report = install.write_wiring(
        env, _wired_home(run), sys.executable, backups, checkout=run.product
    )
    run.record("copilot-wiring", "user", state="created", **report)
    print(json.dumps({"wired": report}, ensure_ascii=False))
    return 0


def unwire(args: argparse.Namespace) -> int:
    """Take out only this run's wiring (what still names the run's data directory) and put back
    what the user had before the run first wired the app; other MCP servers are not touched."""
    run = open_run(args.run_id, _slot_root(args))
    entry = _wiring_entry(run)
    if entry is None or entry.get("state") == "removed":
        raise SystemExit("live: 这个运行没有接线（或已经拆掉），不动 app 的配置")
    install = _install()
    env = dict(os.environ)
    backups = run.dir / "copilot-backups"
    report = install.remove_wiring(env, backups, _wired_home(run))
    restored: list[str] = []
    hooks_before = backups / "hooks.json.before"
    if str(install.hooks_path(env)) in report["removed"] and hooks_before.is_file():
        shutil.copy2(hooks_before, install.hooks_path(env))
        restored.append(str(install.hooks_path(env)))
    server_before = backups / "mcp-tsw.json.before"
    saved: Any = (
        json.loads(server_before.read_text(encoding="utf-8")) if server_before.is_file() else {}
    )
    mcp = install.mcp_path(env)
    if saved.get("tsw") is not None and f"{mcp}#tsw" in report["removed"]:
        data: Any = json.loads(mcp.read_text(encoding="utf-8"))
        data.setdefault("mcpServers", {})["tsw"] = saved["tsw"]
        mcp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        restored.append(f"{mcp}#tsw")
    report["restored"] = restored
    run.record("copilot-wiring", "user", state="removed", **report)
    print(json.dumps({"unwired": report}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------- the slots (CP001 §7)

MAIN_KICKOFF = "qq: 调用 whoami 与 lease_status，只回答结果"
TRUST_KICKOFF = "回复 ok，不做别的"


def _slot_root(args: argparse.Namespace) -> Path:
    named = getattr(args, "slots_dir", None)
    return Path(named).expanduser().resolve() if named else Path(_slots().default_root())


def _point(run: Any, slots: Any) -> None:
    """A slot run's folders are the slots, not folders of its run directory."""
    run.home = slots.home
    run.repo = slots.repo
    run.origin = slots.origin
    run.build = slots.build


def open_run(run_id: str, root: Path | None = None) -> Any:
    """A run of this scenario: in the runs directory, or in the slots' ``runs/``. A slot run whose
    ledger was copied at ``finish`` reads the copy (the slot's ``home`` may be a later run's)."""
    live = _live()
    if not (live.runs_dir() / run_id / "manifest.json").is_file():
        slots = _slots().Slots(root or _slots().default_root())
        if (slots.runs / run_id / "manifest.json").is_file():
            os.environ["TSW_LIVE_RUNS"] = str(slots.runs)
    run = live.Run.open(run_id)
    named = run.manifest().get("slots")
    if named:
        _point(run, _slots().Slots(Path(named)))
        archive = run.dir / "archive"
        if (archive / "ledger").is_dir():
            run.home = archive
    return run


def _slot_run(args: argparse.Namespace) -> tuple[Any, dict[str, Any]]:
    run = open_run(args.run_id, _slot_root(args))
    manifest: dict[str, Any] = run.manifest()
    if not manifest.get("slots"):
        raise SystemExit(f"live: {args.run_id} 不是槽位运行（copilot-e2e prepare --slots）")
    return run, manifest


def _build_in_slot(live: Any, run: Any) -> None:
    """The slot's ``build/`` moved to the checkout's HEAD in place: its path, so the wiring,
    is the same in every run (CP001 §7.2)."""
    live.committed_checkout()
    head = str(run.manifest()["productHead"])
    run.record("dir", "build", ref=str(run.build), commit=head)
    if (run.build / ".git").exists():
        live.git_out(run.build, "fetch", "-q", str(live.ROOT), head)
        live.git_out(run.build, "checkout", "-q", "-f", "--detach", head)
        live.git_out(run.build, "clean", "-q", "-fdx")
    else:
        live.git_out(
            run.build.parent, "clone", "-q", "--no-checkout", str(live.ROOT), str(run.build)
        )
        live.git_out(run.build, "checkout", "-q", "--detach", head)
    build = {"path": str(run.build), "commit": head, "installed": live.installed_state()}
    run.record("dir", "build", state="created", ref=str(run.build), commit=head)
    manifest = run.manifest()
    manifest["build"] = build
    run.save(manifest)


def _new_chat(cs: Any, app: Any, prompt: str, timeout: float) -> str:
    before = {str(s["id"]) for s in app.sessions()}
    app.chat_new(prompt)

    def made() -> str | None:
        fresh = [
            s for s in app.sessions() if s.get("type") == "chat" and str(s["id"]) not in before
        ]
        return str(fresh[0]["id"]) if len(fresh) == 1 else None

    found = cs.wait_for(made, timeout)
    if not found:
        raise SystemExit("live: 没有找到新建的启动器 chat（或同时出现了多个新 chat）")
    return str(found)


def slots_setup(args: argparse.Namespace) -> int:
    """Once: the slot folders, the launcher, both folders added to the app, both trusted by the
    user (the only step that is the user's), the trust sessions archived again."""
    live = _live()
    cs = _slots()
    slots = cs.Slots(_slot_root(args))
    cs.check_outside(slots.root, os.environ.get("TSW_HOME"))
    if slots.root.is_dir() and any(slots.root.iterdir()) and not slots.state_path.is_file():
        # Never take an existing folder (or the repository in it) for a slot root.
        raise SystemExit(f"live: {slots.root} 不是空目录，也不是槽位目录（没有 slots.json）")
    held = cs.owner(slots)
    if held:
        raise SystemExit(f"live: 槽位正由运行 {held} 使用：先运行 finish {held}")
    app = cs.App()
    timeout = args.timeout_minutes * 60
    slots.root.mkdir(parents=True, exist_ok=True)
    slots.home.mkdir(exist_ok=True)
    if not slots.state():
        slots.save({"created": live.utc()})
    if not slots.state().get("projects") or not (slots.repo / ".git").exists():
        cs.reset_repo(slots, REPO_FILES)  # a repository before it is added as one
    launcher = str(slots.state().get("launcher") or "")
    if not launcher or cs.gone(app.status(launcher)):
        intro = cs.launcher_text("回复 ok（本 chat 是 TaskSteward live 测试槽位的启动器）")
        launcher = _new_chat(cs, app, intro, timeout)
        slots.update(launcher=launcher)
    ids = cs.registered(app, slots)
    if set(ids) != {"home", "repo"}:
        cs.ask_launcher(
            app,
            launcher,
            cs.register_text([slots.home, slots.repo]),
            lambda: len(cs.registered(app, slots)) == 2,
            timeout=timeout,
        )
        ids = cs.registered(app, slots)
    kinds = {
        name: (cs.project_at(app.projects(), path) or {}).get("container_kind")
        for name, path in (("home", slots.home), ("repo", slots.repo))
    }
    if kinds != {"home": "folder", "repo": "repository"}:
        raise SystemExit(f"live: 槽位项目的种类不对：{kinds}（应为 home 文件夹、repo 仓库）")
    slots.update(projects=ids, trusted_at=None)
    trust: dict[str, str] = {}
    for name, worktree in (("home", False), ("repo", True)):
        session_name = f"tsw-slot-trust-{name}"
        project = ids[name]
        found = cs.named_session(app, session_name, project)
        if found is None:
            found = cs.ask_launcher(
                app,
                launcher,
                cs.create_text(project, session_name, TRUST_KICKOFF, worktree=worktree),
                lambda n=session_name, i=project: cs.named_session(app, n, i),
                timeout=timeout,
            )
        trust[name] = str(found["id"])
    print(
        json.dumps(
            {
                "user": "在 GitHub Copilot app 中打开下面的会话，出现信任卡片时确认（只此一次）",
                "sessions": {k: f"ghapp://sessions/{v}" for k, v in trust.items()},
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    calm: dict[str, int] = {}

    def ran() -> bool:
        for session in trust.values():
            status = app.status(session)
            ok = (
                not cs.trust_pending(status)
                and not cs.busy(status)
                and status.get("updated_at") != status.get("created_at")
            )
            calm[session] = calm.get(session, 0) + 1 if ok else 0
        return all(n >= 2 for n in calm.values())

    if not cs.wait_for(ran, timeout, poll=10):
        raise SystemExit("live: 信任会话没有在时限内运行完；确认信任后重新运行 slots setup")
    version = app.run("--version").stdout.strip()
    slots.update(trusted_at=live.utc(), app=version, trust_sessions=trust)
    cs.ask_launcher(
        app,
        launcher,
        cs.archive_text(list(trust.values())),
        lambda: cs.all_archived(app, trust.values()),
        timeout=timeout,
    )
    print(json.dumps({"slots": str(slots.root), **slots.state()}, ensure_ascii=False, indent=2))
    return 0


def slots_status(args: argparse.Namespace) -> int:
    cs = _slots()
    slots = cs.Slots(_slot_root(args))
    state = slots.state()
    out: dict[str, Any] = {"slots": str(slots.root), **state}
    if state:
        app = cs.App()
        found = cs.registered(app, slots)
        out["registered"] = found
        out["leftovers"] = cs.slot_sessions(app, found.values())
        launcher = str(state.get("launcher") or "")
        out["launcherGone"] = cs.gone(app.status(launcher)) if launcher else None
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _prepare_slots(args: argparse.Namespace) -> Any:
    live = _live()
    cs = _slots()
    spec = live.scenario(SCENARIO)
    live.no_runtime_override()
    live.committed_checkout()
    slots = cs.Slots(_slot_root(args))
    cs.check_outside(slots.root, os.environ.get("TSW_HOME"))
    app = cs.App()
    held = cs.owner(slots)
    if held:
        raise SystemExit(f"live: 槽位正由运行 {held} 使用（没有收尾）：先运行 finish {held}")
    ready = cs.check_ready(app, slots)
    leftovers = list(ready["leftovers"])
    if leftovers and not getattr(args, "archive_leftovers", False):
        raise SystemExit(
            "live: 槽位项目中还有没有归档的会话（上一次运行没有收尾）："
            + "、".join(leftovers)
            + "；确认后加 --archive-leftovers 由启动器归档"
        )
    os.environ["TSW_LIVE_RUNS"] = str(slots.runs)
    run = live.Run.create(SCENARIO)
    cs.acquire(slots, run.id)  # held until finish; a second run stops here
    try:
        if leftovers:
            cs.ask_launcher(
                app,
                ready["launcher"],
                cs.archive_text(leftovers),
                lambda: cs.all_archived(app, leftovers),
            )
        _point(run, slots)
        manifest = run.manifest()
        manifest.update(
            slots=str(slots.root), projects=ready["projects"], launcher=ready["launcher"]
        )
        run.save(manifest)
        slots.update(current=run.id)
        _build_in_slot(live, run)
        removed = cs.empty_home(slots)
        live.tsw(run, "init", "--claim-sessions", "--host", HOST)
        run.record("dir", "home", state="created", ref=str(run.home), emptied=len(removed))
        refs = cs.reset_repo(slots, REPO_FILES)
        run.record("dir", "repo", state="created", ref=str(run.repo), base=refs["base"])
        run.record("git", "v2-probe", state="created", ref=refs["v2-probe"])
        _configure(
            live,
            run,
            spec,
            host_project=ready["projects"]["repo"],
            home_project=ready["projects"]["home"],
        )
        (run.dir / "OPERATOR.md").write_text(slot_operator(run), encoding="utf-8", newline="\n")
    except BaseException:
        cs.release(slots, run.id)  # nothing of the run is in the app yet
        raise
    return run


def prepare_slots(args: argparse.Namespace) -> int:
    run = _prepare_slots(args)
    print(json.dumps({"runId": run.id, "dir": str(run.dir), "next": "OPERATOR.md"}))
    return 0


def slot_operator(run: Any) -> str:
    return f"""# copilot-e2e（槽位，CP001 §7）：运行 {run.id}

用户不需要操作：槽位 `{run.home}` 与 `{run.repo}` 已在 App 中登记并信任过
（`copilot-e2e slots setup`）。运行 live 的会话依次运行（`copilot-e2e run --yes`
一次做完）：

1. `probe {run.id}`：隔离检查 P1–P3。确认没有真实会话冲突并取得用户同意后，
   `wire {run.id} --yes`：本运行期间本机所有 Copilot 会话经过 tsw 的 hooks（CP001 §6 第 2 步）。
2. `start {run.id}`：启动器 chat 在 `home` 项目中建主会话，账本中出现它的租约即 hooks 已生效。
3. `drive {run.id}`：用 `github session send` 代发派发、验收与开启归档，
   仅用 `github session answer` 回答 T001 的原生表单；出现信任卡片时停下。
4. `verify {run.id}`：A1–A10、P1–P3。
5. `finish {run.id}`：启动器归档本运行剩下的会话，复制账本到 `archive/`，拆线。
"""


def start(args: argparse.Namespace) -> int:
    """The run's main session, made by the launcher in the ``home`` project; its lease in the
    ledger shows that tsw's hooks run in it (CP001 §7.6 item 2)."""
    live = _live()
    cs = _slots()
    run, manifest = _slot_run(args)
    _own(run)
    entry = _wiring_entry(run)
    if entry is None or entry.get("state") != "created":
        raise SystemExit(f"live: 运行 {run.id} 还没有接线：先 wire {run.id} --yes")
    app = cs.App()
    home = str(manifest["projects"]["home"])
    name = f"{run.id}-main"
    found = cs.named_session(app, name, home)
    if found is None:
        run.record(SESSION_KIND, "main", title=name)
        found = cs.ask_launcher(
            app,
            str(manifest["launcher"]),
            cs.create_text(home, name, MAIN_KICKOFF),
            lambda: cs.named_session(app, name, home),
            timeout=args.start_minutes * 60,
        )
    session = str(found["id"])
    run.record(SESSION_KIND, "main", state="created", ref=session, title=name)
    manifest = run.manifest()
    manifest["main"] = session
    run.save(manifest)

    def leased() -> bool:
        return any(
            e["type"] == "controller.lease_acquired"
            and (e["actor"] or {}).get("session_id") == session
            for e in live.events(run)
        )

    if not cs.wait_for(leased, args.start_minutes * 60):
        detail = (
            "主会话没有经过 tsw 的 hooks（账本中没有它的租约）：App 可能要重启才加载接线"
            "（CP001 §7.6 第 2 条）"
        )
        unseen = {"main": session, "hooks": "unseen", "detail": detail}
        print(json.dumps(unseen, ensure_ascii=False))
        return 1
    print(json.dumps({"main": session, "hooks": "seen"}, ensure_ascii=False))
    return 0


def drive(args: argparse.Namespace) -> int:
    live = _live()
    cs = _slots()
    run, manifest = _slot_run(args)
    _own(run)
    main = manifest.get("main")
    if not main:
        raise SystemExit(f"live: 运行 {run.id} 还没有主会话：先 start {run.id}")
    from tools import live_drive  # noqa: PLC0415

    spec = live.scenario(SCENARIO)
    rules = [live_drive.Rule.parse(r, {}) for r in spec.get("drive") or ()]
    return int(
        cs.drive_loop(
            cs.App(),
            rules,
            list(spec.get("done") or ()),
            lambda: live.events(run),
            main=str(main),
            projects=list(manifest["projects"].values()),
            log_path=run.dir / "drive.jsonl",
            timeout=args.drive_minutes * 60,
            poll=args.poll,
            echo=_echo(live, run),
        )
    )


def _echo(live: Any, run: Any) -> Any:
    def echo(text: str) -> None:
        print(live.scrub(text, run), flush=True)

    return echo


def finish(args: argparse.Namespace) -> int:
    """Archive what is left of the run in the slot projects (read back), keep the ledger in the
    run directory, take the wiring out. The wiring and the ledger come first in any case: a
    launcher that does not answer, or an app that went away, never leaves the user's Copilot
    sessions wired to the slot (review of T420)."""
    cs = _slots()
    run, manifest = _slot_run(args)
    _own(run)  # an earlier run never archives a later run's sessions
    slots = cs.Slots(Path(manifest["slots"]))
    left: list[str] = []
    try:
        app = cs.App()
        left = [str(s["id"]) for s in cs.slot_sessions(app, manifest["projects"].values())]
        if left:
            cs.ask_launcher(
                app,
                str(manifest["launcher"]),
                cs.archive_text(left),
                lambda: cs.all_archived(app, left),
                timeout=args.start_minutes * 60,
            )
        for session in left:
            run.record(SESSION_KIND, session, state="archived", ref=session)
    finally:
        entry = _wiring_entry(run)
        if entry is not None and entry.get("state") != "removed":
            unwire(argparse.Namespace(run_id=run.id, slots_dir=str(slots.root)))
        archive = run.dir / "archive"
        if (slots.home / "ledger").is_dir():
            shutil.copytree(slots.home / "ledger", archive / "ledger", dirs_exist_ok=True)
        cs.release(slots, run.id)
    print(json.dumps({"finished": run.id, "archived": left}, ensure_ascii=False))
    return 0


def run_all(args: argparse.Namespace) -> int:
    """A whole run without the user: prepare (reset the slots), wire, start, drive, verify and
    finish; ``finish`` runs even when a step before it failed (``--keep`` leaves a failed run as
    it is for a look in the app)."""
    if not args.yes:
        raise SystemExit(
            "live: run 会接线（本机所有 Copilot 会话经过 tsw 的 hooks）：确认后加 --yes"
        )
    run = _prepare_slots(args)
    step = argparse.Namespace(**{**vars(args), "run_id": run.id})
    print(json.dumps({"runId": run.id, "dir": str(run.dir)}), flush=True)
    code = 1
    try:
        if probe(step):
            return 1
        wire(step)
        code = start(step)
        if code == 0:
            code = drive(step)
        verified = verify(step)
        code = code or verified
    except BaseException:
        code = code or 1  # a step that raised is a failure: --keep keeps it
        raise
    finally:
        if not (args.keep and code):
            finish(step)
    return code


# ---------------------------------------------------------------------- isolated SDK (CP001 §7.8)


def _runtime() -> Path:
    named = os.environ.get("TSW_LIVE_COPILOT_RUNTIME")
    if named:
        return Path(named).resolve()
    root = Path(os.environ["LOCALAPPDATA"]) / "copilot-sdk" / "cli"
    candidates = [
        p
        for p in root.glob("*/copilot-runtime.exe")
        if re.fullmatch(r"\d+(\.\d+)*(-\d+)?", p.parent.name)
    ]
    if not candidates:
        raise SystemExit("live: 找不到 Copilot 运行时，请设置 TSW_LIVE_COPILOT_RUNTIME")
    return max(candidates, key=lambda p: tuple(map(int, re.findall(r"\d+", p.parent.name))))


def _probe_home(live: Any, run: Any, root: Path, main: str, worker: str) -> Any:
    """Separate ledger: the probe's synthetic task and messages never satisfy the App checks."""
    fixture = live.Run(run.id)
    fixture.dir, fixture.home, fixture.build = root, root / "home", run.build
    live.tsw(fixture, "init", "--claim-sessions", "--host", HOST)
    config = live.read_json(fixture.home / "config" / "task-steward.json")
    config["repositories"] = {"probe": {"path": str(root / "no-repository")}}
    config["routine"] = {"enabled": False}
    live.write_config(fixture, config)
    env = live.clean_env(fixture, COPILOT_HOME=str(root / "app"))
    live.tsw(fixture, "host", "render", env=env)
    live.tsw(fixture, "lease", "acquire", "--session", main)

    def command(name: str, **fields: Any) -> Any:
        return live.tool(fixture, name, "orchestrator", main, task_id="T001", **fields)

    command(
        "task_register",
        title="probe",
        repo="probe",
        kind="research",
        goal="probe",
        acceptance=["probe"],
    )
    command("task_plan", reason="probe", dependencies=[], resources=[])
    command("task_dispatch", user_turn=True)
    started = command("attempt_start", purpose="dispatch", user_turn=True)["events"][0]["data"]
    command(
        "attempt_reconcile",
        attempt=started["attempt"],
        generation=started["generation"],
        outcome="created",
        session_ref=worker,
        brief_delivered=True,
    )
    return fixture


def _head(run: Any) -> str:
    manifest = run.manifest()
    return next(
        (
            str(e["ref"])
            for e in manifest["entries"]
            if e["kind"] == "build" and e["name"] == "rebuild"
        ),
        str(manifest["productHead"]),
    )


def probe(args: argparse.Namespace) -> int:
    live = _live()
    run = open_run(args.run_id, _slot_root(args))
    _own(run)
    if run.manifest()["scenario"] != SCENARIO:
        raise SystemExit("live: 只对 copilot-e2e 运行执行隔离探针")
    path = run.dir / "probe.json"
    path.unlink(missing_ok=True)
    head = _head(run)
    if run.product != run.build or live.git_out(run.build, "rev-parse", "HEAD") != head:
        raise SystemExit("live: 探针需要本运行的分支构建")
    runtime = _runtime()
    if not runtime.is_file() or not shutil.which("node"):
        raise SystemExit("live: 隔离探针需要 Node.js 与 Copilot 运行时")
    root = Path(tempfile.mkdtemp(prefix="probe-", dir=run.dir)).resolve()
    main, worker = str(uuid.uuid4()), str(uuid.uuid4())
    fixture = _probe_home(live, run, root, main, worker)
    env = live.clean_env(
        fixture,
        COPILOT_HOME=str(root / "app"),
        TSW_STATE_DIR=str(root / "state"),
        TSW_UPDATE_CHECK="off",
        TSW_COPILOT_GITHUB="off",
        HOME=str(root),
        USERPROFILE=str(root),
    )
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"):
        env.pop(key, None)
    _install().write_wiring(env, fixture.home, sys.executable, checkout=run.build)
    run.record("copilot-probe", root.name, main=main, worker=worker)
    proc = subprocess.run(
        [
            "node",
            str(Path(__file__).with_name("copilot_probe.mjs")),
            str(runtime),
            main,
            worker,
            head,
        ],
        cwd=root,
        env=env,
        timeout=180,
        check=False,
    )
    cleaned = live.read_json(root / "cleaned.json") == {"main": main, "worker": worker}
    if cleaned:
        run.record("copilot-probe", root.name, state="removed")
    if proc.returncode or not cleaned:
        raise SystemExit("live: 隔离探针失败，未确认清理时请核对本次清单")
    evidence = live.read_json(root / "checks.json")
    checks = {k: evidence.get(k) is True for k in ("P1", "P2", "P3")}
    events = live.events(fixture)
    checks["P1"] &= sum(e["type"] == "input.escalated" for e in events) == 1 and native_answer(
        live, events, None
    )
    result = {
        "runId": run.id,
        "head": head,
        "checks": checks,
        "runtime": runtime.parent.name,
        "startedAt": evidence["startedAt"],
    }
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result), flush=True)
    return 0 if all(checks.values()) else 1


# ---------------------------------------------------------------------- verify


def native_answer(
    live: Any, events: list[dict[str, Any]], log: list[dict[str, Any]] | None
) -> bool:
    rule = next(r for r in live.scenario(SCENARIO)["drive"] if r["id"] == "answer-T001")
    asked = live.first(events, "input.escalated", "T001", **rule["after"][0]["data"])
    if not asked:
        return False
    request = asked["data"].get("request_id")
    worker = asked["data"].get("session_ref")
    if not request or not worker or worker != _slots().drive_target("T001", events, None):
        return False
    message = live.first(events, "input.session_message", "T001", request_id=request)
    resolved = live.first(events, "input.resolved", "T001", request_id=request)
    if not message or not resolved:
        return False
    data = message["data"]
    source = resolved["data"].get("source") or {}
    return (
        asked["sequence"] < message["sequence"] < resolved["sequence"]
        and all(e["actor"].get("session_id") == worker for e in (asked, message, resolved))
        and message["actor"].get("via") == "postToolUse"
        and data.get("session_ref") == worker
        and data.get("text") == rule["text"]
        and str(data.get("message_id")).startswith("M-")
        and resolved["data"].get("source_kind") == "user"
        and source.get("channel") == "in-session"
        and source.get("message_ref") == data["message_id"]
        and (
            log is None
            or any(
                r.get("rule") == rule["id"]
                and r.get("state") == "delivered"
                and r.get("via") == "answer"
                and r.get("session") == worker
                and r.get("request") == request
                for r in log
            )
        )
    )


def verify(args: argparse.Namespace) -> int:
    live = _live()
    run = open_run(args.run_id, _slot_root(args))
    found = live.events(run)

    def of(kind: str) -> list[dict[str, Any]]:
        return [e for e in found if e["type"] == kind]

    starts = of("attempt.start_requested")
    submitted = of("worker.submitted")
    adopted = of("attempt.worktree_adopted")
    log = _slots().read_log(run.dir / "drive.jsonl") if run.manifest().get("slots") else None
    archived = [
        e for e in of("attempt.closed") if (e["data"] or {}).get("disposition") == "archived"
    ]
    renamed = [
        e
        for e in of("attempt.session_updated")
        if (e["data"] or {}).get("action") == "title"
        and (e["data"] or {}).get("outcome") == "renamed"
        and (e["data"] or {}).get("reason") == "accepted"
    ]
    checks = {
        "A1": bool(starts) and all((s["data"] or {}).get("create") for s in starts),
        "A2": bool(adopted)
        and all((a["data"] or {}).get("source") == "host" for a in adopted)
        and not any(
            str((a["data"] or {}).get("path", "")).lower().startswith(str(run.home).lower())
            for a in adopted
        ),
        "A3": bool(of("attempt.session_seen")),
        "A4": native_answer(live, found, log),
        "A5": bool(of("review.completed"))
        and any((e["data"] or {}).get("decision") == "finalize" for e in of("review.decision")),
        # Submitted, then verified by the main session (technical acceptance), as host-e2e H4.
        "A6": bool(submitted)
        and all(
            any(
                a["task_id"] == s["task_id"] and a["sequence"] > s["sequence"]
                for a in of("task.accepted")
            )
            for s in submitted
        ),
        # Renamed at the user's acceptance; the session stays until the task is archived.
        "A7": bool(of("task.user_accepted")) and bool(renamed),
        # No session lost. Out-of-scope writes are refused by the guard: covered by the
        # component tier (simulated), not injected in this run.
        "A8": not of("attempt.lost"),
        "A9": all(
            any(e["task_id"] == "T002" for e in of(kind))
            for kind in ("attempt.worktree_adopted", "worker.submitted", "task.user_accepted")
        ),
    }
    observed = {item.upper(): getattr(args, item, "untested") for item in V_ITEMS}
    unattended = None
    if log is not None:
        # A slot run (CP001 section 7): what the drive sent and whether anything needed the user.
        needs = [r for r in log if r.get("state") == "needs-user"]
        unattended = {
            "delivered": [r["rule"] for r in log if r.get("state") == "delivered"],
            "needsUser": needs,
            "finished": any(r.get("state") == "finished" for r in log),
        }
        if observed["V5"] == "untested" and unattended["finished"] and not needs:
            observed["V5"] = "成立（drive 记录：没有会话出现仓库信任卡片）"
    evidence = live.read_json(run.dir / "probe.json")
    current = evidence.get("runId") == run.id and evidence.get("head") == _head(run)
    for key in ("P1", "P2", "P3"):
        checks[key] = current and evidence.get("checks", {}).get(key) is True
    ok = all(checks.values())
    result = {
        "runId": run.id,
        "scenario": SCENARIO,
        "checks": checks,
        # ``passed`` is what ``live.py list`` reads; ``ok`` is kept for earlier readers.
        "passed": ok,
        "ok": ok,
        # Optional (OPERATOR.md): sessions archived with sessions.archive_on_accept turned on
        # for the run, each after its branch was pushed and its worktree clean.
        "A10": bool(archived),
        "observed": observed,
        # The app observations (CP001 section 4) are the operator's, not checks: one not given
        # is listed here, never counted as a pass or a failure.
        "unobserved": [k for k, v in observed.items() if v == "untested"],
        # V1 as the ledger shows it: tsw's hooks (session_seen, turn ends) and MCP calls
        # (submissions) came from the worker sessions.
        "V1_ledger": bool(of("attempt.session_seen"))
        and bool(of("worker.turn_ended"))
        and bool(submitted),
        "adopted": [live.scrub(str((a["data"] or {}).get("path")), run) for a in adopted],
        "unattended": unattended,
        "probe": evidence if current else "NOT VERIFIED: missing or stale probe.json",
        "evidence": "App: A1-A9; isolated SDK/MCP: present_question, stage_file, /mcp reload; "
        "injected: probe preToolUse/postToolUse; simulated: GitHub (bare origin, push only)",
    }
    (run.dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def run(argv: list[str]) -> int:
    """Entry point ``tools/live.py`` hands a Copilot scenario to."""
    parser = argparse.ArgumentParser(prog="live.py copilot-e2e")
    parser.add_argument("--runs-dir")
    parser.add_argument("--slots-dir", help="槽位根目录（默认 TSW_LIVE_SLOTS 或 %%LOCALAPPDATA%%）")
    parser.add_argument("scenario", choices=(SCENARIO,))
    steps = parser.add_subparsers(dest="step", required=True)

    def timeouts(p: argparse.ArgumentParser) -> None:
        p.add_argument("--start-minutes", type=float, default=15, help="等启动器与主会话的上限")
        p.add_argument("--drive-minutes", type=float, default=180, help="drive 的上限")
        p.add_argument("--poll", type=float, default=10)

    pr = steps.add_parser("prepare")
    pr.add_argument("--slots", action="store_true", help="用两个测试文件夹槽位（CP001 §7）")
    pr.add_argument("--archive-leftovers", action="store_true")
    pr.set_defaults(handler=prepare)
    sl = steps.add_parser("slots").add_subparsers(dest="slot_step", required=True)
    se = sl.add_parser("setup")
    se.add_argument("--timeout-minutes", type=float, default=30)
    se.set_defaults(handler=slots_setup)
    sl.add_parser("status").set_defaults(handler=slots_status)
    for name, handler in (("probe", probe), ("start", start), ("drive", drive), ("finish", finish)):
        sp = steps.add_parser(name)
        sp.add_argument("run_id")
        timeouts(sp)
        sp.set_defaults(handler=handler)
    ra = steps.add_parser("run")
    ra.add_argument("--yes", action="store_true")
    ra.add_argument("--keep", action="store_true", help="失败时不收尾，留着在 App 中查看")
    ra.add_argument("--archive-leftovers", action="store_true")
    timeouts(ra)
    ra.set_defaults(handler=run_all)
    rb = steps.add_parser("rebuild")
    rb.add_argument("run_id")
    rb.set_defaults(handler=rebuild)
    w = steps.add_parser("wire")
    w.add_argument("run_id")
    w.add_argument("--yes", action="store_true")
    w.set_defaults(handler=wire)
    u = steps.add_parser("unwire")
    u.add_argument("run_id")
    u.set_defaults(handler=unwire)
    v = steps.add_parser("verify")
    v.add_argument("run_id")
    for item in V_ITEMS:
        v.add_argument(f"--{item}", default="untested", help=f"CP001 §4 {item.upper()} 的实测结果")
    v.set_defaults(handler=verify)
    args = parser.parse_args(argv)
    if args.runs_dir:
        os.environ["TSW_LIVE_RUNS"] = args.runs_dir
    return int(args.handler(args))
