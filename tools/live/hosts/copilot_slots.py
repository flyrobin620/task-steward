"""Two reusable folder slots for ``copilot-e2e`` (CP001 §7): trusted once, then unattended.

The Copilot app keeps a folder's trust with its project, and a project is the folder's path. A
run that reuses the same two folders, the data directory ``home`` (a folder project) and the test
repository ``repo`` (a repository project), therefore needs the user only the first time, when the
two projects are added and trusted (``slots setup``). Every run after that resets the folders'
contents in place (the data directory made again, the repository put back on a fixed baseline
commit) and runs without the user:

- ``App`` is the app's own command line (``github.exe``, app 1.6): ``project list``,
  ``session list`` / ``status`` and ``session send`` (a message that reaches the session as the
  user's own words, CP001 §5), ``chat new``.
- The command line cannot make a session in a local project nor archive one (CP001 §7.1). A chat
  outside every project, the **launcher**, does both on a written instruction; what it did is
  read back from the app, never taken from its answer (``ask_launcher``).
- ``drive_step`` sends the scenario's messages (``drive`` rules, as ``tools/live_drive.py``) with
  ``session send``, to sessions of the two slot projects only, and stops on a repository trust
  card: after the first setup there must be none.

Nothing here reads the app's database or a session's transcript: the app's state comes from its
command line only.
"""

# The app's JSON and the ledger are walked generically.
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from tools.checks.repo import child_env

GITHUB_ENV = "TSW_LIVE_GITHUB"  # another app command line (tests use a stand-in)
SLOTS_ENV = "TSW_LIVE_SLOTS"
STATE = "slots.json"
LOCK = "slots.lock"  # the run that owns the slots, from prepare to finish
LAUNCHER_TAG = "[tsw-live 启动器]"
PREWARM = "copilot-prewarm-"  # the app's pool of ready worktrees
# A fixed author, committer and date: the baseline commit is the same object in every run, so
# the repository project the user trusted sees the same content again (CP001 §7.1 item 6).
BASE_IDENTITY = {
    "GIT_AUTHOR_NAME": "live",
    "GIT_AUTHOR_EMAIL": "live@example.com",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+00:00",
    "GIT_COMMITTER_NAME": "live",
    "GIT_COMMITTER_EMAIL": "live@example.com",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+00:00",
}
GIT_CONFIG = ("-c", "core.autocrlf=false", "-c", "core.safecrlf=false")
LONG_PREFIX = "\\\\?\\"  # the app writes some paths with it (CP001 section 3.3 item 3)


# ---------------------------------------------------------------------- the app's command line


def github_command(env: Mapping[str, str] | None = None) -> list[str]:
    """``TSW_LIVE_GITHUB`` (a ``.py`` stand-in runs with this Python), the app's installed
    ``github.exe``, or a ``github`` on ``PATH``."""
    environ = os.environ if env is None else env
    named = environ.get(GITHUB_ENV)
    if named:
        path = Path(named)
        return [sys.executable, "-X", "utf8", str(path)] if path.suffix == ".py" else [str(path)]
    local = environ.get("LOCALAPPDATA")
    if local:
        exe = Path(local) / "Programs" / "GitHub Copilot" / "github.exe"
        if exe.is_file():
            return [str(exe)]
    found = shutil.which("github")
    if found:
        return [found]
    raise SystemExit("live: 找不到 GitHub Copilot app 的命令行 github（app 1.6 起自带）")


def _norm(path: str | Path) -> str:
    text = str(path)
    if text.startswith(LONG_PREFIX):
        text = text[len(LONG_PREFIX) :]
    return os.path.normcase(str(Path(text).resolve()))


def same_path(a: str | Path, b: str | Path) -> bool:
    """Two paths name the same folder (the app writes some with a long-path prefix)."""
    return bool(str(a)) and bool(str(b)) and _norm(a) == _norm(b)


def inside(path: str | Path, base: Path) -> bool:
    if not str(path):
        return False
    target, root = _norm(path), _norm(base)
    return target == root or target.startswith(root.rstrip("\\/") + os.sep)


def archived(status: Mapping[str, Any]) -> bool:
    return bool(status.get("archived") or status.get("archived_at"))


def gone(status: Mapping[str, Any]) -> bool:
    """Archived, or no longer in the app at all (deleted: ``status`` is empty)."""
    return not status or archived(status)


def busy(status: Mapping[str, Any]) -> bool:
    activity = status.get("activity") or {}
    return str(activity.get("status") or "") not in ("", "idle")


def awaiting_input(status: Mapping[str, Any]) -> bool:
    """Whether the session is blocked on a native ``ask_user`` form (CP016 §4)."""
    return bool(status.get("awaiting_user_input") or status.get("awaiting_input"))


def trust_pending(status: Mapping[str, Any]) -> bool:
    """The session waits for the user's repository trust decision (``repository_trust``, which
    only the user can give from the trust card, CP001 §3.2 item 2)."""
    trust = status.get("repository_trust")
    if isinstance(trust, Mapping):
        if trust.get("requires_user_consent") is False:
            return False
        state = str(trust.get("state") or trust.get("status") or "")
        return state not in ("trusted", "granted", "confirmed")
    if trust:
        return True
    activity = status.get("activity") or {}
    return "trust" in str(activity.get("status") or "")


class App:
    """The running Copilot app through its command line."""

    def __init__(self, command: list[str] | None = None, timeout: float = 60) -> None:
        self.command = command if command is not None else github_command()
        self.timeout = timeout

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*self.command, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.timeout,
            check=False,
        )

    def json(self, *args: str) -> Any:
        proc = self.run(*args, "--json")
        if proc.returncode != 0:
            raise SystemExit(
                f"live: github {' '.join(args)} 失败：{proc.stderr.strip() or proc.stdout.strip()}"
            )
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"live: github {' '.join(args)} 的输出不是 JSON：{exc}") from exc

    def projects(self) -> list[dict[str, Any]]:
        return [dict(p) for p in self.json("project", "list") or ()]

    def sessions(self) -> list[dict[str, Any]]:
        """Sessions and chats not archived (the app's list leaves archived ones out)."""
        return [dict(s) for s in self.json("session", "list") or ()]

    def status(self, session: str) -> dict[str, Any]:
        """The session's status; empty when the app has no such session (deleted)."""
        proc = self.run("session", "status", session, "--json")
        if proc.returncode != 0:
            said = f"{proc.stdout}\n{proc.stderr}"
            if f"{session} not found" in said:
                return {}  # the app's own answer for a deleted session
            raise SystemExit(f"live: github session status {session} 失败：{said.strip()[:300]}")
        try:
            return dict(json.loads(proc.stdout) or {})
        except json.JSONDecodeError as exc:
            raise SystemExit(f"live: github session status 的输出不是 JSON：{exc}") from exc

    def send(self, session: str, text: str) -> dict[str, Any]:
        """One message, as the user's own words; ``delivered`` only on the app's own receipt."""
        try:
            proc = self.run("session", "send", session, text)
        except subprocess.TimeoutExpired:
            return {"state": "unknown", "detail": "github session send 超时"}
        out = proc.stdout.strip()
        if proc.returncode == 0 and out == f"Message sent to {session}.":
            return {"state": "delivered"}
        if proc.returncode != 0:
            return {"state": "failed", "detail": (proc.stderr.strip() or out)[:300]}
        return {"state": "unknown", "detail": f"没有收到投递回执：{out[:200]}"}

    def answer(self, session: str, text: str) -> dict[str, Any]:
        """Answer a session's open native ``ask_user`` form (CP016 §4)."""
        try:
            proc = self.run("session", "answer", session, text)
        except subprocess.TimeoutExpired:
            return {"state": "unknown", "detail": "github session answer 超时"}
        out = proc.stdout.strip()
        if proc.returncode == 0:
            return {"state": "delivered"}
        return {"state": "failed", "detail": (proc.stderr.strip() or out)[:300]}

    def chat_new(self, prompt: str) -> None:
        proc = self.run("chat", "new", "--prompt", prompt)
        if proc.returncode != 0:
            raise SystemExit(f"live: github chat new 失败：{proc.stderr.strip()}")


# ---------------------------------------------------------------------- slots


def default_root(env: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if env is None else env
    named = environ.get(SLOTS_ENV)
    if named:
        return Path(named).expanduser().resolve()
    base = environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "tsw-live" / "copilot-slots"


class Slots:
    """The slot root: ``home`` and ``repo`` (the two app projects) and what is not a project."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.home = root / "home"
        self.repo = root / "repo"
        self.origin = root / "origin.git"
        self.build = root / "build"
        self.runs = root / "runs"
        self.state_path = root / STATE

    def state(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return {}
        data: dict[str, Any] = json.loads(self.state_path.read_text(encoding="utf-8"))
        return data

    def save(self, state: Mapping[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    def update(self, **fields: Any) -> dict[str, Any]:
        state = {**self.state(), **fields}
        self.save(state)
        return state

    def project_ids(self) -> dict[str, str]:
        projects = self.state().get("projects") or {}
        return {k: str(v) for k, v in projects.items() if v}


def owner(slots: Slots) -> str | None:
    path = slots.root / LOCK
    return path.read_text(encoding="utf-8").strip() if path.is_file() else None


def acquire(slots: Slots, run_id: str) -> None:
    """Take the slots for ``run_id`` (atomically: one run at a time resets and uses them)."""
    try:
        fd = os.open(slots.root / LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        held = owner(slots)
        raise SystemExit(
            f"live: 槽位正由运行 {held} 使用（没有收尾）：先运行 finish {held}"
        ) from None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(run_id + "\n")


def release(slots: Slots, run_id: str) -> None:
    if owner(slots) == run_id:
        (slots.root / LOCK).unlink()


def check_owner(slots: Slots, run_id: str) -> None:
    """Only the run that owns the slots changes them (its build, wiring, sessions, ledger)."""
    held = owner(slots)
    if held != run_id:
        raise SystemExit(
            f"live: 运行 {run_id} 不是槽位当前的运行（当前：{held or '无'}），不改动槽位；"
            "只读的 verify 仍可运行"
        )


def check_outside(root: Path, real_home: str | None) -> None:
    """The slots never live inside the data directory of the session that runs live: a session
    opened there would read that directory's instructions too (as for a run directory)."""
    if not real_home:
        return
    if inside(root, Path(real_home).expanduser()):
        raise SystemExit(
            f"live: 槽位目录 {root} 在当前会话的数据目录 {real_home} 之中；"
            f"用 --slots-dir（或 {SLOTS_ENV}）放到别处"
        )


# ---------------------------------------------------------------------- resetting the folders


def _git(cwd: Path, *args: str, stdin: bytes | None = None, env: Mapping[str, str] | None = None):
    proc = subprocess.run(
        ["git", *GIT_CONFIG, *args],
        cwd=cwd,
        input=stdin,
        capture_output=True,
        env={**child_env(), **(env or {})},
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise SystemExit(f"live: git {' '.join(args)} 失败：{err}")
    return proc.stdout.decode("utf-8", "replace").strip()


def _tree(repo: Path, files: Mapping[str, str]) -> str:
    lines = []
    for name in sorted(files):
        if "/" in name:
            raise ValueError(f"baseline files are top-level only: {name}")
        blob = _git(repo, "hash-object", "-w", "--stdin", stdin=files[name].encode("utf-8"))
        lines.append(f"100644 blob {blob}\t{name}\n")
    return _git(repo, "mktree", stdin="".join(lines).encode("utf-8"))


def _commit(repo: Path, tree: str, message: str, parent: str | None = None) -> str:
    args = ["commit-tree", tree, "-m", message]
    if parent:
        args += ["-p", parent]
    return _git(repo, *args, env=BASE_IDENTITY)


def baseline(repo: Path, files: Mapping[str, str]) -> tuple[str, str]:
    """The baseline commit of ``main`` and the ``v2-probe`` commit on it (CP001 §4 V2), written
    with a fixed identity and date: the same objects in every run."""
    base = _commit(repo, _tree(repo, files), "initial")
    probe = _commit(repo, _tree(repo, {**files, "V2.md": "v2 probe\n"}), "v2 probe", base)
    return base, probe


def _refs(repo: Path, prefix: str) -> list[str]:
    out = _git(repo, "for-each-ref", "--format=%(refname)", prefix)
    return [line for line in out.splitlines() if line]


def worktrees(repo: Path) -> list[str]:
    """The repository's linked worktrees that belong to a session (paths). The main one is left
    out, and so are the app's own prewarmed worktrees (``copilot-prewarm-*``, detached, no
    branch): a pool the app keeps for new sessions, not an earlier run's (T420 live run)."""
    out = _git(repo, "worktree", "list", "--porcelain")
    found: list[str] = []
    for block in out.split("\n\n"):
        lines = block.splitlines()
        path = next((x[len("worktree ") :] for x in lines if x.startswith("worktree ")), "")
        if not path or same_path(path, repo):
            continue
        if Path(path).name.startswith(PREWARM) and "detached" in lines:
            continue
        found.append(path)
    return found


def reset_repo(slots: Slots, files: Mapping[str, str]) -> dict[str, str]:
    """``repo`` back to the baseline, in place: the folder and its ``.git`` stay (the project and
    its trust are the folder), everything else the earlier run left goes. ``origin.git`` is made
    again with ``main`` only (the app bases a worktree on ``origin/main``)."""
    repo = slots.repo
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo / ".git").exists():
        _git(repo, "init", "-q", "--initial-branch=main")
    _git(repo, "worktree", "prune")
    left = worktrees(repo)
    if left:
        raise SystemExit(
            "live: 测试仓库还有 worktree（上一次运行的会话没有归档）：" + "、".join(left)
        )
    base, probe = baseline(repo, files)
    _git(repo, "checkout", "-q", "-f", "--detach", base)
    for ref in _refs(repo, "refs/heads") + _refs(repo, "refs/tags") + _refs(repo, "refs/copilot"):
        _git(repo, "update-ref", "-d", ref)
    for ref in _refs(repo, "refs/remotes"):
        _git(repo, "update-ref", "-d", ref)
    _git(repo, "checkout", "-q", "-f", "-B", "main", base)
    _git(repo, "branch", "-q", "-f", "v2-probe", probe)
    _git(repo, "clean", "-q", "-fdx")
    if slots.origin.exists():
        rmtree(slots.origin)
    _git(slots.root, "init", "-q", "--bare", "--initial-branch=main", str(slots.origin))
    remotes = _git(repo, "remote").split()
    if "origin" in remotes:
        _git(repo, "remote", "set-url", "origin", str(slots.origin))
    else:
        _git(repo, "remote", "add", "origin", str(slots.origin))
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "fetch", "-q", "origin")
    _git(repo, "branch", "-q", "--set-upstream-to=origin/main", "main")
    return {"base": base, "v2-probe": probe}


def _writable(func: Callable[..., Any], path: str, _exc: Any) -> None:
    Path(path).chmod(stat.S_IWRITE)  # git leaves its objects read-only on Windows
    func(path)


def rmtree(path: Path) -> None:
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_writable)
    else:  # pragma: no cover - Python 3.10 and 3.11
        shutil.rmtree(path, onerror=_writable)  # pyright: ignore[reportDeprecated]


def empty_home(slots: Slots) -> list[str]:
    """Empty ``home`` but keep the folder itself (the app's folder project is the folder)."""
    if not slots.state_path.is_file():
        raise SystemExit(f"live: {slots.root} 不是登记过的槽位目录（没有 {STATE}），不清空")
    slots.home.mkdir(parents=True, exist_ok=True)
    removed = []
    for child in sorted(slots.home.iterdir()):
        if child.is_dir() and not child.is_symlink():
            rmtree(child)
        else:
            child.chmod(stat.S_IWRITE)
            child.unlink()
        removed.append(child.name)
    return removed


# ---------------------------------------------------------------------- what is in the slots


def project_at(projects: Iterable[Mapping[str, Any]], path: Path) -> dict[str, Any] | None:
    for project in projects:
        if same_path(str(project.get("main_repo_path") or ""), path):
            return dict(project)
    return None


def registered(app: App, slots: Slots) -> dict[str, str]:
    """The two slot projects, read back from the app by path."""
    projects = app.projects()
    found = {}
    for name, path in (("home", slots.home), ("repo", slots.repo)):
        project = project_at(projects, path)
        if project is not None:
            found[name] = str(project["id"])
    return found


def slot_sessions(app: App, ids: Iterable[str]) -> list[dict[str, Any]]:
    """The sessions of the slot projects the app still lists (not archived)."""
    chosen = set(ids)
    return [
        s for s in app.sessions() if s.get("type") == "session" and s.get("project_id") in chosen
    ]


def check_ready(app: App, slots: Slots) -> dict[str, Any]:
    """Before a run: both projects still registered at their folders with the IDs the setup
    recorded, the launcher there, and no session of an earlier run left in the slot projects
    (their hooks and MCP servers still name the same data directory, CP001 §7.4 step 1)."""
    state = slots.state()
    if not state.get("trusted_at"):
        raise SystemExit("live: 槽位还没有登记（先运行 copilot-e2e slots setup）")
    expected = slots.project_ids()
    found = registered(app, slots)
    if found != expected:
        raise SystemExit(
            f"live: App 中的槽位项目与登记时不同（登记 {expected}，现在 {found}）；"
            "项目被移除或换了目录时重新运行 slots setup"
        )
    launcher = str(state.get("launcher") or "")
    if not launcher or gone(app.status(launcher)):
        raise SystemExit("live: 启动器 chat 不在了；重新运行 slots setup（项目与信任保留）")
    return {
        "projects": expected,
        "launcher": launcher,
        "leftovers": [str(s["id"]) for s in slot_sessions(app, expected.values())],
    }


# ---------------------------------------------------------------------- the launcher


def launcher_text(*steps: str) -> str:
    body = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
    return (
        f"{LAUNCHER_TAG} 只做下面编号的事，按顺序，不做别的，不问问题，不建文件：\n{body}\n"
        "做完只回复每一步工具调用的原始结果。"
    )


def register_text(paths: Sequence[Path]) -> str:
    return launcher_text(*(f"用 add_repository 登记本地目录（参数 path）：{p}" for p in paths))


def create_text(
    project: str, name: str, prompt: str, *, worktree: bool = False, permission: str = "auto"
) -> str:
    where = '，workspace_type 为 "worktree"' if worktree else ""
    return launcher_text(
        f"用 create_session 新建会话：project_id 为 {project}{where}，name 为 {name}，"
        "coordinate_with_creator 为 false，不设 notify_on_idle，kickoff.mode 为 interactive，"
        f"kickoff.permission_mode 为 {permission}，kickoff.prompt 为下面 <prompt> 与 </prompt> "
        f"之间的文字（原样，不加任何内容）：<prompt>{prompt}</prompt>"
    )


def archive_text(sessions: Sequence[str]) -> str:
    return launcher_text(*(f"用 archive_session 归档会话 {s}" for s in sessions))


def wait_for(
    check: Callable[[], Any],
    timeout: float,
    poll: float = 5,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """``check()`` until it returns something true, or ``None`` at the deadline."""
    deadline = clock() + timeout
    while True:
        found = check()
        if found:
            return found
        if clock() > deadline:
            return None
        sleep(poll)


def ask_launcher(
    app: App,
    launcher: str,
    text: str,
    check: Callable[[], Any],
    *,
    timeout: float = 600,
    poll: float = 5,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """Send one instruction to the launcher and wait until the app shows it done (``check``)."""
    sent = app.send(launcher, text)
    if sent["state"] != "delivered":
        raise SystemExit(f"live: 给启动器的指令没有送达（{sent}）；在 App 中查看后重试")
    found = wait_for(check, timeout, poll, sleep=sleep)
    if not found:
        raise SystemExit(
            f"live: 启动器在 {int(timeout)} 秒内没有做完（{text.splitlines()[1][:80]}…）；"
            "在 App 中查看启动器 chat 后重试"
        )
    return found


def named_session(app: App, name: str, project: str) -> dict[str, Any] | None:
    for session in app.sessions():
        if session.get("name") == name and session.get("project_id") == project:
            return session
    return None


def all_archived(app: App, sessions: Iterable[str]) -> bool:
    return all(gone(app.status(s)) for s in sessions)


# ---------------------------------------------------------------------- drive


def drive_target(rule_to: str, events: Sequence[Mapping[str, Any]], main: str | None) -> str | None:
    """The session a message goes to: the run's main session (the one the launcher made), or
    the session the task's current attempt is bound to (the last ``attempt.bound``)."""
    if rule_to == "main":
        return main
    found: str | None = None
    for e in events:
        if e.get("type") == "attempt.bound" and e.get("task_id") == rule_to:
            ref = (e.get("data") or {}).get("session_ref")
            found = str(ref) if ref else found
    return found


def bound_sessions(events: Iterable[Mapping[str, Any]]) -> list[str]:
    out: list[str] = []
    for e in events:
        if e.get("type") == "attempt.bound":
            ref = str((e.get("data") or {}).get("session_ref") or "")
            if ref and ref not in out:
                out.append(ref)
    return out


def check_target(status: Mapping[str, Any], projects: Iterable[str]) -> str | None:
    """Why a message must not go to this session (``None``: it may)."""
    if not status:
        return "App 中没有这个会话"
    if archived(status):
        return "会话已归档"
    if status.get("project_id") not in set(projects):
        return "会话不属于本槽位的两个项目，拒绝发送"
    return None


def read_log(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def native_question(rule: Any, events: list[dict[str, Any]], session: str) -> str | None:
    """Only answer the scenario's open question in its original worker, never a later form."""
    from tools import live_drive  # noqa: PLC0415

    for event in reversed(events):
        if event.get("task_id") != rule.to:
            continue
        if event["type"] in ("input.resolved", "input.handed_off"):
            return None
        if event["type"] == "input.escalated":
            data = event["data"]
            if data.get("session_ref") == session and any(
                live_drive.matches(condition, event) for condition in rule.after
            ):
                return data.get("request_id")
            return None
    return None


def drive_loop(
    app: App,
    rules: Sequence[Any],
    done_when: Sequence[Mapping[str, Any]],
    read_events: Callable[[], list[dict[str, Any]]],
    *,
    main: str | None,
    projects: Iterable[str],
    log_path: Path,
    timeout: float,
    poll: float = 10,
    tries: int = 3,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    echo: Callable[[str], None] = print,
    stamp: Callable[[], str] = lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
) -> int:
    """Send each rule's message once its events are in the ledger (``tools/live_drive.py``), with
    ``github session send``: 0 when every rule was delivered and ``done_when`` holds, 1 on a
    timeout, a failure or a delivery whose result is unknown (never sent again), 2 when a
    session waits for the user's repository trust decision (CP001 §7.4 step 5)."""
    from tools import live_drive  # noqa: PLC0415 - the driver is loaded from its file

    allowed = list(projects)
    deadline = clock() + timeout
    trusted: set[str] = set()

    def note(**record: Any) -> None:
        record = {"time": stamp(), **record}
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        echo(json.dumps(record, ensure_ascii=False))

    while True:
        log = read_log(log_path)
        last = {str(r["rule"]): str(r.get("state")) for r in log if r.get("rule") != "-"}
        sent = [rule for rule, state in last.items() if state == "delivered"]
        stuck = [rule for rule, state in last.items() if state not in ("delivered", "failed")]
        if stuck:
            note(rule="-", state="stopped", detail=f"{stuck[0]} 的投递结果未知，不自动重发")
            return 1
        events = read_events()
        acted = {str((e.get("actor") or {}).get("session_id") or "") for e in events}
        for session in [*([main] if main else []), *bound_sessions(events)]:
            if session in trusted:
                continue
            if trust_pending(app.status(session)):
                note(
                    rule="-",
                    state="needs-user",
                    session=session,
                    detail="会话在等用户确认仓库信任（只有用户能确认）",
                )
                return 2
            if session in acted:
                trusted.add(session)  # it ran under tsw's hooks: its kickoff is past the card
        for rule in live_drive.due(rules, events, sent):
            failures = sum(
                1 for r in log if r.get("rule") == rule.id and r.get("state") == "failed"
            )
            if failures >= tries:
                note(rule="-", state="stopped", detail=f"{rule.id} 已失败 {failures} 次")
                return 1
            session = drive_target(rule.to, events, main)
            if session is None:
                continue  # no session for it yet
            status = app.status(session)
            refused = check_target(status, allowed)
            if refused is not None:
                note(rule=rule.id, state="failed", to=rule.to, session=session, detail=refused)
                continue
            native = rule.id == "answer-T001"
            if native and not awaiting_input(status):
                continue  # the ledger precedes the form; never fall back to a chat message
            if awaiting_input(status):
                request = native_question(rule, events, session) if native else None
                if not request:
                    note(rule="-", state="needs-user", session=session, detail="非预期的提问框")
                    return 2
                note(
                    rule=rule.id,
                    state="sending",
                    to=rule.to,
                    session=session,
                    via="answer",
                    request=request,
                    text=rule.text,
                )
                result = app.answer(session, rule.text)
                note(
                    rule=rule.id,
                    to=rule.to,
                    session=session,
                    via="answer",
                    request=request,
                    **result,
                )
                if result.get("state") != "delivered":
                    break
                continue
            if busy(status):
                continue  # sent at the session's next turn boundary
            note(rule=rule.id, state="sending", to=rule.to, session=session, text=rule.text)
            result = app.send(session, rule.text)
            note(rule=rule.id, to=rule.to, session=session, **result)
            if result.get("state") != "delivered":
                break  # stopped at the top of the next round, before anything else is sent
        if all(r.id in sent for r in rules) and all(live_drive.holds(c, events) for c in done_when):
            note(rule="-", state="finished")
            return 0
        if clock() > deadline:
            missing = [r.id for r in rules if r.id not in sent]
            note(rule="-", state="timeout", detail=f"未发送：{missing}")
            return 1
        sleep(poll)
