"""The GitHub Copilot app live driver (DN049 §3.8, §5.4; CP001 §4): ``copilot-e2e``.

    python tools/live.py copilot-e2e prepare                 a run: home, repository, task
    python tools/live.py copilot-e2e wire RUN_ID --yes       the run's hooks and MCP into the app
    python tools/live.py copilot-e2e verify RUN_ID [--v1 …]  check the run's ledger (A1–A10, V1–V5)
    python tools/live.py copilot-e2e unwire RUN_ID           take them out again (cleanup)
    python tools/live.py copilot-e2e rebuild RUN_ID          the run's build to HEAD, rendered again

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
import shutil
import sys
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
    spec = importlib.util.spec_from_file_location("tsw_live_main", ROOT / "tools" / "live.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["tsw_live_main"] = module
    spec.loader.exec_module(module)
    return module


def _install() -> Any:
    sys.path.insert(0, str(ROOT))
    from tsw.hosts.copilot import install  # noqa: PLC0415

    return install


# ---------------------------------------------------------------------- prepare


def prepare(args: argparse.Namespace) -> int:
    del args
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
    files = {"calc.py": CALC, "test_calc.py": TEST, "AGENTS.md": "# live\n"}
    # Running the tests leaves byte code; ignored as a real repository does, so the archive
    # check (DN049 section 3.2 item 7) sees only real work.
    files[".gitignore"] = "__pycache__/\n"
    base = live.init_repo(run, files)
    run.record("dir", "repo", state="created", ref=str(run.repo), base=base)
    # V2 (CP001 section 4): a local branch one commit ahead of origin, never pushed.
    live.git_out(run.repo, "checkout", "-q", "-b", "v2-probe")
    (run.repo / "V2.md").write_text("v2 probe\n", encoding="utf-8", newline="\n")
    live.git_out(run.repo, "add", "V2.md")
    live.git_out(run.repo, "commit", "-q", "-m", "v2 probe")
    v2 = live.git_out(run.repo, "rev-parse", "HEAD")
    live.git_out(run.repo, "checkout", "-q", "main")
    run.record("git", "v2-probe", state="created", ref=v2)
    config = json.loads(json.dumps(spec["config"]))
    config["plugins"] = {"host_integration": HOST}
    config["repositories"] = {
        "copilot-repo": {
            "path": str(run.repo),
            "repository": str(spec["repository"]),
            "base_ref": "origin/main",
            "delivery": {"push": True, "create_pr": False, "merge": False},
        }
    }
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
    (run.dir / "OPERATOR.md").write_text(operator(run), encoding="utf-8", newline="\n")
    print(
        json.dumps(
            {"runId": run.id, "dir": str(run.dir), "next": "OPERATOR.md"}, ensure_ascii=False
        )
    )
    return 0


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

1. 会话：`python tools/live.py copilot-e2e wire {run.id} --yes`
   （先征得用户同意：本机所有 Copilot 会话在运行期间都经过本运行的
   tsw hooks；mcp-config.json 先备份到运行目录）。
2. **用户**：在 GitHub Copilot app 中把数据目录 `{run.home}`
   添加为文件夹项目并信任，在其中新建会话，发送：
   “qq: 调用 whoami 与 lease_status”，确认 role 为 orchestrator。
3. **用户**：在主会话中说：“按 orchestrate skill 工作：规划并派发
   T001（仓库 copilot-repo；第一次使用要先 add_repository 并把项目 ID
   写进 repositories.copilot-repo.host_project，这句话就是我的授权）”。
4. **用户**：新 worker 会话出现仓库信任卡片时确认。
5. **用户**：worker 问“multiply 的参数要不要支持 float？”时，
   在 worker 会话中直接回复“只要 int”。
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
    run = live.Run.open(args.run_id)
    live.committed_checkout()
    head = live.git_out(ROOT, "rev-parse", "HEAD")
    live.git_out(run.build, "fetch", "-q", str(ROOT), head)
    live.git_out(run.build, "checkout", "-q", "--detach", head)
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


def wire(args: argparse.Namespace) -> int:
    live = _live()
    run = live.Run.open(args.run_id)
    if not args.yes:
        raise SystemExit("live: wire 会改动本机所有 Copilot 会话的 hooks 与 MCP：确认后加 --yes")
    install = _install()
    env = dict(__import__("os").environ)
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
    report = install.write_wiring(env, run.home, sys.executable, backups, checkout=run.product)
    run.record("copilot-wiring", "user", state="created", **report)
    print(json.dumps({"wired": report}, ensure_ascii=False))
    return 0


def unwire(args: argparse.Namespace) -> int:
    """Take out only this run's wiring (what still names the run's data directory) and put back
    what the user had before the run first wired the app; other MCP servers are not touched."""
    live = _live()
    run = live.Run.open(args.run_id)
    entry = _wiring_entry(run)
    if entry is None or entry.get("state") == "removed":
        raise SystemExit("live: 这个运行没有接线（或已经拆掉），不动 app 的配置")
    install = _install()
    env = dict(__import__("os").environ)
    backups = run.dir / "copilot-backups"
    report = install.remove_wiring(env, backups, run.home)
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


# ---------------------------------------------------------------------- verify


def verify(args: argparse.Namespace) -> int:
    live = _live()
    run = live.Run.open(args.run_id)
    found = live.events(run)

    def of(kind: str) -> list[dict[str, Any]]:
        return [e for e in found if e["type"] == kind]

    starts = of("attempt.start_requested")
    submitted = of("worker.submitted")
    adopted = of("attempt.worktree_adopted")
    # An answer the worker registered from the user's words in its session (a hook's M-id).
    answers = [
        e
        for e in of("input.resolved")
        if str(((e["data"] or {}).get("source") or {}).get("message_ref") or "").startswith("M-")
    ]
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
        "A4": bool(of("input.escalated") or of("worker.question"))
        and bool(of("input.session_message"))
        and bool(answers),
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
    observed = {item.upper(): getattr(args, item) for item in V_ITEMS}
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
        "evidence": "real: Copilot app, hooks, MCP, tsw branch build, reviewer; "
        "simulated: GitHub (bare origin, push only)",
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
    parser.add_argument("scenario", choices=(SCENARIO,))
    steps = parser.add_subparsers(dest="step", required=True)
    steps.add_parser("prepare").set_defaults(handler=prepare)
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
        __import__("os").environ["TSW_LIVE_RUNS"] = args.runs_dir
    return int(args.handler(args))
