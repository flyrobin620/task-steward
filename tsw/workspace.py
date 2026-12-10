"""Where a worker works on a repository task and what its brief tells it about the repository.

A task whose repository is configured with a local git checkout (``repositories.<id>.path``)
gets a git worktree of that checkout inside its execution directory,
``<workdir>/<repository id>``, and its session is started in that worktree. The host then loads
the repository's own configuration: skills, ``.mcp.json`` servers, project plugins, hooks,
settings and ``CLAUDE.md`` (CC006 §3). Two things it does not do, so the brief does them:

- it does not read the repository's ``AGENTS.md`` (the data directory above holds a
  ``CLAUDE.md``), so the brief lists the repository's instruction files
  (``repositories.<id>.instructions``) for the worker to read and follow;
- it does not load the data directory's skills (skill discovery stops at the repository root),
  so the brief lists them with their paths.

A repository without a usable checkout (no ``path``, a missing directory, not a git
repository) gets no worktree: the session starts in the execution directory as before.

A new attempt that takes over the execution directory of an earlier replaced or closed attempt
of the same task (DN002 §5.4) keeps the worktree it finds there and the branch it is on, with
whatever is uncommitted: nothing is fetched, switched or cleaned (CC006 §3.3, T344).
"""

from __future__ import annotations

import contextlib
import os
import shlex
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from tsw.config import EffectiveConfig, resolve_path, resolve_repository
from tsw.errors import rejected
from tsw.home import CLAIM_FILE, Home, workdir_path
from tsw.storage.fs import atomic_write
from tsw.winproc import no_window

DEFAULT_INSTRUCTIONS = ("AGENTS.md", "CLAUDE.md", ".github/copilot-instructions.md")
# Where the work starts when the repository names no base_ref (the first that resolves).
BASE_CANDIDATES = ("{remote}/HEAD", "{remote}/main", "{remote}/master", "main", "master", "HEAD")
# The data directory's skills for the main session only (tsw host render writes them).
ORCHESTRATOR_SKILLS = (
    "tsw-orchestrate",
    "orchestrate",
    "handle-input",
    "task-intake",
    "teams-chat",
)
# Where the host integration may render the skill on choosing a repository's gh account, relative
# to the data directory (Claude Code, CC006 §4.1). The brief points at it when it is there.
GH_ACCOUNT_SKILL = Path(".claude") / "skills" / "gh-account" / "SKILL.md"
GIT_TIMEOUT = 60
# The prefix of a Windows long path a host may report (CP012 §2.2).
LONG_PATH = "\\\\?\\"


@dataclass(frozen=True)
class Workspace:
    """The repository part of a task's brief, and the worktree when there is one."""

    repo_id: str
    instructions: tuple[str, ...]
    checkout: Path | None  # the configured local checkout, when it is a git repository
    worktree: Path | None  # <workdir>/<repo_id>, when there is a checkout
    branch: str | None
    remote: str
    base_ref: str | None  # as configured; None: the first of BASE_CANDIDATES that resolves
    missing: str | None  # why there is no worktree
    # The repository's GitHub account (DN003 §3.4, ``auth_profile`` → ``accounts``):
    # (account, host, profile) when configured; ``github`` says whether the repository is on
    # GitHub at all, so that a brief can still say how to find the account.
    gh_account: tuple[str, str, str] | None = None
    github: bool = False
    # The earlier attempt whose worktree this one keeps (DN002 §5.4), when it does.
    taken_over: str | None = None


def plan(  # noqa: PLR0917 - the workspace is planned from exactly these inputs
    home: Home,
    config: EffectiveConfig,
    row: Any,
    attempt_id: str,
    workdir: str,
    takeover: str | None = None,
    extra_repo: str | None = None,
) -> Workspace | None:
    """The workspace of the task in ``row``; None when its repository is not configured.

    ``extra_repo`` names one of the task's extra repositories (DN039 §1, T381) to plan instead of
    its own: its worktree is ``<workdir>/<its id>`` on a branch of the same name.

    ``takeover`` names the earlier attempt of the task whose execution directory this one takes
    over (DN002 §5.4): when a worktree of the configured repository is already there on a
    branch, that worktree and its branch are kept instead of a branch of this attempt's own.
    """
    repo_id = resolve_repository(
        config, extra_repo if extra_repo is not None else str(row["repo"] or "")
    )
    if repo_id is None:
        return None
    # Indexed by the ID itself: an ID may contain dots (``my.repo``), which config.get would
    # read as nesting.
    repositories: dict[str, Any] = config.get("repositories", {}) or {}
    repo: dict[str, Any] = repositories.get(repo_id) or {}
    instructions = tuple(str(p) for p in (repo.get("instructions") or DEFAULT_INSTRUCTIONS))
    remote = str(repo.get("remote") or "origin")
    base_ref = str(repo["base_ref"]) if repo.get("base_ref") else None
    raw = str(repo.get("path") or "")
    checkout = resolve_path(home, raw) if raw else None  # relative: to the data directory
    task_id = str(row["task_id"])
    branch = str(config.get("worktrees.branch_pattern")).format(
        task_id_lower=task_id.lower(), task_id=task_id, attempt=attempt_id
    )
    directory = workdir_path(home, workdir)
    worktree = directory / repo_id
    missing = None
    if checkout is None:
        missing = "配置中没有仓库路径（repositories.<id>.path）"
    elif not _plain_name(repo_id) or not _same(worktree.parent, directory):
        # The worktree must be a direct child of the execution directory, never elsewhere.
        missing = f"仓库 id {repo_id!r} 不能用作执行目录下的目录名"
    elif not checkout.is_dir():
        missing = f"仓库路径 {checkout} 不存在"
    elif _git(checkout, "rev-parse", "--git-dir")[0] != 0:
        missing = f"仓库路径 {checkout} 不是 git 仓库"
    elif _git(checkout, "check-ref-format", "--branch", branch)[0] != 0 or branch.startswith("-"):
        missing = f"分支名 {branch!r}（worktrees.branch_pattern）不是合法的分支名"
    account, github = _gh_account(config, repo)
    if missing is not None:
        return Workspace(
            repo_id, instructions, None, None, None, remote, base_ref, missing, account, github
        )
    assert checkout is not None
    kept = _kept_branch(checkout, worktree) if takeover else None
    return Workspace(
        repo_id,
        instructions,
        checkout,
        worktree,
        kept or branch,
        remote,
        base_ref,
        None,
        account,
        github,
        takeover if kept else None,
    )


def _kept_branch(checkout: Path, worktree: Path) -> str | None:
    """The branch of the worktree a new attempt takes over, if it is one to keep: the
    directory itself (no link) is the top of a worktree of the configured repository and is on
    a branch. Anything else is left to ``ensure``, which refuses what it cannot use."""
    if worktree.is_symlink() or not worktree.is_dir() or not _contained(worktree):
        return None
    code, head, _ = _git(worktree, "symbolic-ref", "--quiet", "--short", "HEAD")
    top = _git(worktree, "rev-parse", "--show-toplevel")[1]
    if (
        code != 0
        or not head
        or head.startswith("-")
        or not top
        or not _same(Path(top), worktree)
        or not _same(_common_dir(worktree), _common_dir(checkout))
    ):
        return None
    return head


def _contained(path: Path) -> bool:
    """Whether ``path`` is itself, not a link or junction to somewhere else."""
    resolved = os.path.normcase(os.path.realpath(path))
    return resolved == os.path.normcase(str(Path(os.path.realpath(path.parent)) / path.name))


def _gh_account(
    config: EffectiveConfig, repo: dict[str, Any]
) -> tuple[tuple[str, str, str] | None, bool]:
    """The repository's GitHub account from its ``auth_profile``, and whether it is on GitHub
    (``provider: github``, or no provider but an ``owner/name``)."""
    provider = str(repo.get("provider") or "").lower()
    github = provider == "github" or (not provider and bool(repo.get("repository")))
    profile = str(repo.get("auth_profile") or "")
    accounts: dict[str, Any] = config.get("accounts", {}) or {}
    found: Any = accounts.get(profile) if profile else None
    if not isinstance(found, dict):
        return None, github
    entry = cast("dict[str, Any]", found)
    entry_provider = str(entry.get("provider") or "").lower()
    name = str(entry.get("account") or "")
    if entry_provider and entry_provider != "github":
        # The account names the provider explicitly: the repository is not on GitHub, whatever
        # its owner/name looks like.
        return None, False
    if entry_provider != "github" or not name:
        return None, github
    host = str(entry.get("host") or repo.get("host") or "github.com")
    return (name, host, profile), True


def _plain_name(name: str) -> bool:
    """A single path component that names the same directory on every platform."""
    bad = set('/\\:*?"<>|') | {chr(c) for c in range(32)}
    return (
        bool(name)
        and name not in (".", "..")
        and not (set(name) & bad)
        and name == name.strip(" .")
    )


def ensure(ws: Workspace) -> dict[str, Any]:
    """Create the worktree (idempotent) and return what is recorded about it.

    An existing worktree on the task's branch is used as it is (a later generation of the same
    attempt, or the worktree of an attempt taken over). Anything else at that path is refused,
    as is a git command that fails: the caller records nothing then.
    """
    assert ws.checkout is not None and ws.worktree is not None and ws.branch is not None
    path, branch = ws.worktree, ws.branch
    # Whatever is there must be the directory itself: a link or a Windows junction (which
    # is_symlink does not report) would put the worktree outside the execution directory.
    redirected = not _contained(path)
    if path.is_symlink() or redirected or (path.exists() and not path.is_dir()):
        raise rejected("worktree 路径已有其他内容", reason="worktree_conflict", path=str(path))
    if path.exists():
        code, head, _ = _git(path, "rev-parse", "--abbrev-ref", "HEAD")
        top = _git(path, "rev-parse", "--show-toplevel")[1]
        if (
            code == 0
            and head == branch
            and _same(Path(top), path)
            and _same(_common_dir(path), _common_dir(ws.checkout))  # the configured repository's
        ):
            return _record(ws, base=None, created=False, fetched=False)
        if any(path.iterdir()):
            raise rejected("worktree 路径已有其他内容", reason="worktree_conflict", path=str(path))
    fetched = _git(ws.checkout, "fetch", "--quiet", ws.remote)[0] == 0
    has_branch = (
        _git(ws.checkout, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[0] == 0
    )
    if has_branch:
        args = ["worktree", "add", str(path), branch]
        base = None
    else:
        base = _base(ws)
        args = ["worktree", "add", "-b", branch, str(path), base]
    code, _, err = _git(ws.checkout, *args)
    if code != 0:
        raise rejected(
            "无法创建 worktree", reason="worktree_unavailable", path=str(path), error=err[-500:]
        )
    return _record(ws, base=base, created=True, fetched=fetched)


def spare_command(ws: Workspace) -> tuple[str, dict[str, Any]]:
    """The ``git worktree add`` a claimed spare session runs itself (DN038, T363).

    The host lets a session move only into a folder it made, so tsw plans the worktree (fetch,
    branch, base) exactly as :func:`ensure` would but leaves creating it to the session. Nothing
    may be at the path yet: a worktree that is already there (an attempt taken over) was not made
    by the session, which could then not move into it.
    """
    assert ws.checkout is not None and ws.worktree is not None and ws.branch is not None
    path, branch = ws.worktree, ws.branch
    if path.exists() or path.is_symlink():
        raise rejected(
            "worktree 路径已存在：备用会话只能移到自己建的目录",
            reason="spare_dir_exists",
            path=str(path),
        )
    fetched = _git(ws.checkout, "fetch", "--quiet", ws.remote)[0] == 0
    has_branch = (
        _git(ws.checkout, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[0] == 0
    )
    checkout = shlex.quote(_slashes(ws.checkout))
    target = shlex.quote(_slashes(path))
    if has_branch:
        base = None
        command = f"git -C {checkout} worktree add {target} {shlex.quote(branch)}"
    else:
        base = _base(ws)
        command = (
            f"git -C {checkout} worktree add -b {shlex.quote(branch)} {target} {shlex.quote(base)}"
        )
    record = _record(ws, base=base, created=False, fetched=fetched)
    record["by_session"] = True
    return command, record


def _slashes(path: Path) -> str:
    """A path as the session's shell (Git Bash on Windows) takes it."""
    return str(path).replace("\\", "/")


def _record(ws: Workspace, *, base: str | None, created: bool, fetched: bool) -> dict[str, Any]:
    assert ws.worktree is not None
    return {
        "repo": ws.repo_id,
        "path": str(ws.worktree),
        "branch": ws.branch,
        "base": base,
        "created": created,
        "fetched": fetched,
        **({"taken_over": ws.taken_over} if ws.taken_over else {}),
    }


def _base(ws: Workspace) -> str:
    """The base the branch starts from; only a name that resolves to a commit reaches git."""
    assert ws.checkout is not None
    # A configured base_ref is a git revision as written (``HEAD^{commit}`` included); only the
    # built-in candidates have a {remote} to fill in.
    candidates = (
        (ws.base_ref,)
        if ws.base_ref
        else tuple(c.format(remote=ws.remote) for c in BASE_CANDIDATES)
    )
    for ref in candidates:
        if not ref.startswith("-") and _commit(ws.checkout, ref):
            return ref
    raise rejected(
        "找不到 worktree 的基线", reason="worktree_unavailable", repo=ws.repo_id, base=ws.base_ref
    )


def _commit(checkout: Path, ref: str) -> bool:
    found = _git(
        checkout, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"
    )
    return found[0] == 0


def _common_dir(directory: Path) -> Path:
    """The repository a checkout or worktree belongs to (its shared ``.git``)."""
    out = _git(directory, "rev-parse", "--path-format=absolute", "--git-common-dir")[1]
    return Path(out) if out else directory / ".nonexistent"


def _same(a: Path, b: Path) -> bool:
    def key(p: Path) -> str:
        return os.path.normcase(os.path.realpath(p))

    return key(a) == key(b)


def _git(directory: Path, *args: str) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(directory), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT,
            creationflags=no_window(),
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, "", str(exc)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


# ---------------------------------------------------------------- worktrees the host makes


def host_base(ws: Workspace) -> str:
    """The base a host-made worktree starts from (DN049 §3.2 item 5): the configured
    ``base_ref``, which must be a remote branch (the host bases worktrees on what the remote
    has), else the remote's default branch. Refused when it is not a remote branch."""
    assert ws.checkout is not None
    if ws.base_ref:
        if not ws.base_ref.startswith(f"{ws.remote}/"):
            raise rejected(
                f"宿主建的 worktree 以远程分支为基线：repositories.{ws.repo_id}.base_ref 须是 "
                f"{ws.remote}/<分支>（现为 {ws.base_ref}）",
                reason="base_ref_not_remote",
                repo=ws.repo_id,
                base_ref=ws.base_ref,
            )
        return ws.base_ref
    head = _git(ws.checkout, "symbolic-ref", "--quiet", f"refs/remotes/{ws.remote}/HEAD")[1]
    prefix = "refs/remotes/"
    return head[len(prefix) :] if head.startswith(prefix) else f"{ws.remote}/main"


def adopt(
    home: Home,
    ws: Workspace,
    worktree: Any,
    *,
    taken: Iterable[Path] = (),
    others: Iterable[Path] = (),
) -> dict[str, Any]:
    """Check the worktree a host made for an attempt's session and say what is registered
    (DN049 §3.2 item 3): it is a worktree of the configured repository, its top is the given
    path, it is on the given branch, it is not inside another execution directory (``others``)
    and no unfinished attempt registered it (``taken``). Refused otherwise; nothing is written
    then. On success the worktree's own git directory gets ``tsw-claim`` naming the data
    directory (``tsw.home.claiming_home``)."""
    if not isinstance(worktree, dict):
        raise rejected(
            "回执的 worktree 须为 {path, branch}", reason="invalid_input", field="worktree"
        )
    fields = cast("dict[str, Any]", worktree)
    raw_path, branch = fields.get("path"), fields.get("branch")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise rejected("回执的 worktree 缺少 path", reason="invalid_input", field="worktree.path")
    assert ws.checkout is not None
    path = Path(raw_path.strip().removeprefix(LONG_PATH))
    problems: list[str] = []
    if not path.is_dir():
        problems.append("目录不存在")
    else:
        top = _git(path, "rev-parse", "--show-toplevel")[1]
        if not top or not _same(Path(top), path):
            problems.append("不是 worktree 的顶层目录")
        if not _same(_common_dir(path), _common_dir(ws.checkout)):
            problems.append(f"不是配置的仓库 {ws.repo_id} 的 worktree")
        current = _git(path, "rev-parse", "--abbrev-ref", "HEAD")[1]
        if isinstance(branch, str) and branch and current != branch:
            problems.append(f"不在分支 {branch} 上（当前 {current or '未知'}）")
        if any(_same(path, t) for t in taken):
            problems.append("已被另一个未结束的 attempt 登记")
        if any(_inside(path, o) for o in others):
            problems.append("在另一个 attempt 的执行目录中")
    if problems:
        raise rejected(
            f"不能登记宿主建的 worktree {path}：{'；'.join(problems)}",
            reason="worktree_rejected",
            path=str(path),
            problems=problems,
        )
    head = _git(path, "rev-parse", "HEAD")[1]
    current = _git(path, "rev-parse", "--abbrev-ref", "HEAD")[1]
    git_dir = _git(path, "rev-parse", "--path-format=absolute", "--git-dir")[1]
    if git_dir:
        with contextlib.suppress(OSError):
            atomic_write(Path(git_dir) / CLAIM_FILE, str(home.root).encode("utf-8"))
    return {
        "repo": ws.repo_id,
        "path": str(path),
        "branch": current or branch,
        "head": head or None,
        "source": "host",
    }


def current_branch(path: Path) -> str | None:
    """The branch a worktree is on now (a host may rename it after it was registered)."""
    code, out, _ = _git(path, "rev-parse", "--abbrev-ref", "HEAD")
    return out if code == 0 and out and out != "HEAD" else None


def head_commit(path: Path) -> str | None:
    code, out, _ = _git(path, "rev-parse", "HEAD")
    return out if code == 0 and out else None


def uncommitted(path: Path) -> list[str]:
    """The uncommitted changes of a worktree (``git status --porcelain``), as lines."""
    code, out, _ = _git(path, "status", "--porcelain")
    if code != 0:
        return [f"无法读取 {path} 的状态"]
    return [line for line in out.splitlines() if line.strip()]


def safe_to_close(path: Path, remote: str) -> list[str]:
    """Why a host-made worktree may not be archived yet (DN049 §3.2 item 7): uncommitted
    changes, or a head that no remote branch contains (neither merged nor pushed). Empty when
    it is safe; a worktree that is gone is safe (nothing left to lose)."""
    if not path.is_dir():
        return []
    problems: list[str] = []
    dirty = uncommitted(path)
    if dirty:
        problems.append(f"有 {len(dirty)} 处未提交的改动")
    code, out, _ = _git(path, "branch", "-r", "--contains", "HEAD")
    pushed = any(line.strip().startswith(f"{remote}/") for line in out.splitlines())
    if code != 0 or not pushed:
        problems.append("当前提交既没有合并也没有推送到远程")
    return problems


def _inside(path: Path, root: Path) -> bool:
    target = os.path.normcase(os.path.realpath(path))
    base = os.path.normcase(os.path.realpath(root))
    return target == base or target.startswith(base.rstrip("\\/") + os.sep)


# ------------------------------------------------------------------------------------- the brief


def home_skills(home: Home, root: Path | None = None) -> list[tuple[str, str, Path]]:
    """The data directory's skills a worker may use: (name, description, SKILL.md), from where
    the host renders them (``root``; Claude Code's ``.claude/skills`` when not given)."""
    found: list[tuple[str, str, Path]] = []
    root = root if root is not None else home.root / ".claude" / "skills"
    if not root.is_dir():
        return found
    for skill in sorted(root.glob("*/SKILL.md")):
        name, description = _frontmatter(skill)
        name = name or skill.parent.name
        if name not in ORCHESTRATOR_SKILLS:
            found.append((name, description, skill))
    return found


def _frontmatter(path: Path) -> tuple[str, str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return "", ""
    fields: dict[str, str] = {}
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            key, sep, value = line.partition(":")
            if sep and not line.startswith((" ", "\t")):
                fields[key.strip()] = value.strip().strip("\"'")
    return fields.get("name", ""), fields.get("description", "")


def brief_section(
    ws: Workspace,
    skills: list[tuple[str, str, Path]],
    workdir: str,
    *,
    gh_skill: Path | None = None,
    spare: tuple[str, str] | None = None,
    skills_dir: str = ".claude/skills/",
    host_made: Mapping[str, Any] | None = None,
) -> str:
    """The brief's "仓库与 worktree" section; ``gh_skill`` is the rendered gh-account skill;
    ``spare`` the spare session claimed for the task and the folder it moves to (DN038);
    ``skills_dir`` where the host renders the data directory's skills; ``host_made`` what
    ``attempt_start`` returned for a host that makes the worktree itself (DN049 §3.2)."""
    files = "、".join(f"`{p}`" for p in ws.instructions)
    lines = ["## 仓库与 worktree", ""]
    if ws.worktree is not None and host_made is not None:
        lines.append(
            f"- 会话目录：宿主为本会话新建的仓库 {ws.repo_id} 的 git worktree（基线 "
            f"`{host_made.get('base')}`；主会话登记后，whoami 的 writable_roots 列出它的路径）。"
            "宿主按仓库自己的配置加载它的 skill 与设置；分支名以 worktree 当前的分支为准，需要时"
            "自己与主分支同步。不要另建 worktree 或 clone。"
        )
        if host_made.get("takes_over"):
            commit = host_made.get("base_commit")
            lines.append(
                f"- 本 attempt 接手 {host_made['takes_over']}（DN002 §5.4）：开始工作前先在自己的"
                f" worktree 中把分支重置到它的提交 `{commit}`（`git reset --hard {commit}`；"
                "本地分支在同一仓库的 worktree 间共享，不需要推送），再看 `git log` 了解现场。"
            )
        lines.append(f"- 报告草稿与其他非仓库产物写在执行目录 `{workdir}`，不要写进仓库。")
    elif ws.worktree is not None and spare is not None:
        lines += [
            f"- 会话目录：`{ws.worktree}`，是仓库 {ws.repo_id} 的 git worktree，"
            f"分支 `{ws.branch}`：本任务由备用会话 {spare[0]} 认领，"
            "会话自己用 `git worktree add` 建好它并移到这里"
            "（DN038），之后宿主按仓库自己的配置加载它的 skill、`.mcp.json`、项目插件、hooks"
            " 与设置、CLAUDE.md。需要时自己与主分支同步。不要另建 worktree 或 clone。",
            f"- 报告草稿与其他非仓库产物写在执行目录 `{workdir}`（会话目录的上级），不要写进仓库。",
        ]
    elif spare is not None:
        lines += [
            f"- tsw 没有为仓库 {ws.repo_id} 创建 worktree：{ws.missing}。本任务由备用会话 "
            f"{spare[0]} 认领，会话目录是它自己建的 `{spare[1]}`（执行目录之下）；需要仓库时在"
            "执行目录下建 worktree。",
        ]
    elif ws.worktree is not None and ws.taken_over:
        lines += [
            f"- 会话目录：`{ws.worktree}`，是仓库 {ws.repo_id} 的 git worktree，"
            f"分支 `{ws.branch}`：本 attempt 接手 {ws.taken_over} 的执行目录（DN002 §5.4），"
            "沿用它的 worktree 与当前分支，tsw 没有切换分支、fetch 或清理，未提交的改动原样保留。"
            "开始前先看 `git status` 与 "
            "`git log` 了解现场（已有的提交、PR 与未提交的改动），需要时自己与主分支同步。会话就在"
            "这里启动，宿主按仓库自己的配置加载它的 skill、`.mcp.json`、项目插件、hooks 与设置、"
            "CLAUDE.md。不要另建 worktree 或 clone。",
            f"- 报告草稿与其他非仓库产物写在执行目录 `{workdir}`（会话目录的上级），不要写进仓库。",
        ]
    elif ws.worktree is not None:
        lines += [
            f"- 会话目录：`{ws.worktree}`，是仓库 {ws.repo_id} 的 git worktree，分支 `{ws.branch}`"
            "（预启动或派发时由 tsw 创建；需要时自己与主分支同步）。会话就在这里启动，宿主按仓库"
            "自己的配置加载它的 skill、`.mcp.json`、项目插件、hooks 与设置、CLAUDE.md。不要另建 "
            "worktree 或 clone。",
            f"- 报告草稿与其他非仓库产物写在执行目录 `{workdir}`（会话目录的上级），不要写进仓库。",
        ]
    else:
        lines += [
            f"- tsw 没有为仓库 {ws.repo_id} 创建 worktree：{ws.missing}。会话在执行目录中启动；"
            "需要仓库时在执行目录下建 worktree。",
        ]
    lines += [
        f"- 仓库指令文件：开始工作前完整阅读并遵守仓库根目录中的 {files}（不存在的跳过）；改动某个"
        "子目录前，也读该子目录中的同名文件。宿主不会自动加载 AGENTS.md。报告中写明读了哪些。",
    ]
    account_line = _account_line(ws, gh_skill)
    if account_line:
        lines.append(account_line)
    if ws.worktree is not None and skills:
        lines.append(
            f"- 数据目录的 skill：会话目录在 git 仓库中时，宿主不加载数据目录 `{skills_dir}` 中的"
            " skill。任务需要时直接读对应的 SKILL.md 并照做："
        )
        lines += [f"  - `{name}`：{desc}（`{path}`）" for name, desc, path in skills]
    return "\n".join(lines) + "\n\n"


def extra_brief_section(
    ws: Workspace, delivery: dict[str, Any], *, gh_skill: Path | None = None
) -> str:
    """The brief's subsection on one of the task's extra repositories (DN039 §1, T381):
    its worktree, instruction files, gh account and the delivery rules that differ from the
    task's own repository."""
    yes = {True: "是", False: "否"}
    files = "、".join(f"`{p}`" for p in ws.instructions)
    lines = [f"### 附加仓库 {ws.repo_id}", ""]
    if ws.worktree is not None and ws.taken_over:
        lines.append(
            f"- worktree：`{ws.worktree}`，分支 `{ws.branch}`：沿用 {ws.taken_over} 的 worktree 与"
            "当前分支，未提交的改动原样保留；开始前先看 `git status` 与 `git log`。"
        )
    elif ws.worktree is not None:
        lines.append(
            f"- worktree：`{ws.worktree}`，分支 `{ws.branch}`（由 tsw 创建；需要时自己与该仓库的"
            "主分支同步）。在这个目录中改动、提交、推送该仓库，不要另建 worktree 或 clone。"
        )
    else:
        lines.append(
            f"- tsw 没有为仓库 {ws.repo_id} 创建 worktree：{ws.missing}。需要时在执行目录下建"
            f" `{ws.repo_id}` worktree。"
        )
    lines += [
        f"- 仓库指令文件：改动这个仓库之前完整阅读并遵守它根目录中的 {files}（不存在的跳过），"
        "改动子目录前也读该子目录中的同名文件；报告中写明读了哪些。",
        f"- 授权（`repositories.{ws.repo_id}.delivery`）：推送 {yes[bool(delivery.get('push'))]}；"
        f"开 PR {yes[bool(delivery.get('create_pr'))]}；"
        f"合并 {yes[bool(delivery.get('merge'))]}。",
        "- 交付：按这个仓库自己的规则开 PR、过门禁与评审，意见都回复并解决；仓库规定须用户确认的"
        "改动在本会话中问用户。授权合并时自己合并（命令明确指向这个仓库：`gh pr merge <编号> -R "
        "<host>/<owner>/<name>`），等该仓库主分支上合并提交的 CI 通过，`submit` 时写进 "
        "`extra_merges`；没有合并授权时不合并，报告写明 PR 由谁合并。自评审（`review_run`）同时"
        "评审这个仓库的 worktree（它自己的 base..HEAD，DN039 §2），合并的 PR head 必须是最后一轮"
        "评审记下的这个仓库的 HEAD；报告中单独列出这个仓库的改动与最后评审的 HEAD。",
    ]
    account_line = _account_line(ws, gh_skill)
    if account_line:
        lines.append(account_line)
    return "\n".join(lines) + "\n\n"


def _account_line(ws: Workspace, gh_skill: Path | None) -> str:
    """The brief's line on the repository's gh account (CC006 §4.1, T279); empty off GitHub."""
    if not ws.github:
        return ""
    how = (
        f"按 `gh-account` skill（`{gh_skill}`）只对一条命令选择账号"
        if gh_skill is not None
        else "只对一条命令选择账号（`GH_TOKEN` 前缀等）"
    )
    if ws.gh_account is not None:
        name, host, profile = ws.gh_account
        return (
            f"- gh 账号：仓库账号为 `{name}`（{host}，配置 `repositories.{ws.repo_id}.auth_profile`"
            f" 为 `{profile}`）。用 gh 建 PR、合并、查看 CI 或用 git 推送之前，核对 gh 当前账号是否"
            f"就是它；不一致时{how}，不用 `gh auth switch`。"
        )
    find = (
        f"按 `gh-account` skill（`{gh_skill}`）第 1 节确定仓库账号"
        if gh_skill is not None
        else "先确定仓库账号（仓库 owner 对应的已登录账号；确定不了时问用户）"
    )
    return (
        f"- gh 账号：配置中没有为仓库 {ws.repo_id} 指定账号"
        f"（`repositories.{ws.repo_id}.auth_profile`）。"
        f"用 gh 建 PR、合并、查看 CI 或用 git 推送之前，{find}并核对 gh 当前账号；不一致时只对一条"
        "命令选择账号，不用 `gh auth switch`。"
    )
