"""One self-review round for the calling worker (DN004 §2–§4): ``tsw review run`` / ``review_run``.

Every reviewer is a process tsw starts and waits for (``codex-app-server``, ``claude-headless``,
``copilot-cli``): tsw reads its answer back and records it, the answer never passes through the
worker (DN004 §3).

The round is recorded before the reviewer is called (``review_start``), the request and the
result are written by tsw into ``runs/<task>/<attempt>/review/`` (workers never write ``runs/``),
and the round always ends in the ledger: ``review_complete`` with a result that satisfies the
output contract, or ``review_fail`` (E02 retry, or ``review.unavailable`` once retries are used
up). Triage and the iterate / finalize / escalate decision stay with the worker.

Only one round per attempt runs at a time (a file lock in ``locks/``). Everything that can be
checked before the round is opened is checked first; anything that goes wrong after it is
opened is recorded as a failed round.
"""

# Ledger rows and reviewer JSON are walked generically.
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false

from __future__ import annotations

import contextlib
import json
import os
import subprocess
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from tsw import guidance, lease
from tsw.config import (
    SEVERITIES,
    EffectiveConfig,
    load_config,
    resolve_path,
    resolve_repository,
)
from tsw.errors import ErrorCode, TswError, rejected
from tsw.home import Home, workdir_path
from tsw.host.identity import Identity, adopted_worktrees, resolve
from tsw.ledger import Ledger
from tsw.locks import FileLock
from tsw.machine import guards
from tsw.machine.base import Caller
from tsw.machine.model import last_round_number, loads, review_cycle, row_dict
from tsw.machine.runner import run_tool
from tsw.machine.worker import CATEGORIES, VERDICTS, validate_result
from tsw.plugins.catalog import SESSIONS
from tsw.review import claude, copilot, selection
from tsw.review.codex import ReviewRun, extract_json, resolve_executable
from tsw.review.selection import REVIEWERS, Reviewer
from tsw.storage.fs import FsStorage
from tsw.winproc import no_window
from tsw.workspace import plan

# Reviewers that cannot run commands: tsw writes the round's diff for them (DN004 §3.1).
NO_SHELL = frozenset({"claude-headless", "copilot-cli"})
EXECUTABLES: dict[str, Callable[[str | None], str]] = {
    "codex-app-server": resolve_executable,
    "claude-headless": claude.resolve,
    "copilot-cli": copilot.resolve,
}
# Reviewers an earlier version had and this one removed: a round one of them opened is retried
# with the configured reviewer (DN004 §3.2).
REMOVED = frozenset({"claude-subagent"})


def implemented() -> tuple[str, ...]:
    """Every reviewer ``review_run`` can use in this version."""
    return tuple(REVIEWERS)


# Where a task's work usually starts, when the worker does not name a base.
BASE_CANDIDATES = ("origin/HEAD", "origin/main", "main", "origin/master", "master")


def ledger_for(home: Home, config: EffectiveConfig, machine: str, *, timeout: float = 30) -> Ledger:
    storage = FsStorage(
        home, segment_max_bytes=int(config.get("ledger.segment_max_mb")) << 20, lock_timeout=timeout
    )
    return Ledger(
        home, storage, checkpoint_every=int(config.get("ledger.checkpoint_every")), machine=machine
    )


def git(workdir: Path, *args: str) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(workdir), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            creationflags=no_window(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def commit_id(workdir: Path, rev: str | None) -> str | None:
    """The full commit ID ``rev`` names in ``workdir``, or None (options are never passed on)."""
    if not rev or rev.startswith("-"):
        return None
    return git(workdir, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}")


@dataclass
class Context:
    home: Home
    config: EffectiveConfig
    ledger: Ledger
    who: Identity
    caller: Caller
    reviewer: Reviewer
    executable: str | None
    session: str
    model: str
    effort: str
    cycle: int
    open_round: int | None
    job_id: str | None = None
    cancelled: Callable[[], bool] | None = None

    def command(self, stage: str) -> dict[str, str]:
        return {"command_id": f"review:{self.job_id}:{stage}"} if self.job_id else {}


@dataclass
class RepoScope:
    """One extra repository a round reviews (DN039 §2, T387): its worktree and range."""

    repo: str
    worktree: Path
    head: str
    base: str | None


def prepare(
    home: Home,
    env: Mapping[str, str],
    cwd: Path,
    *,
    machine: str | None = None,
) -> Context:
    config = load_config(home).require_valid()
    machine = machine or lease.this_machine()
    ledger = ledger_for(home, config, machine)
    with ledger.view() as conn:
        who = resolve(conn, home, env, cwd)
        require_worker(who)
        row = row_dict(
            conn.execute("SELECT * FROM tasks WHERE task_id = ?", (who.task_id,)).fetchone()
        )
        opened = (
            row_dict(
                conn.execute(
                    "SELECT round, reviewer FROM review_rounds WHERE task_id = ? AND attempt = ? "
                    "AND cycle = ? AND verdict IS NULL ORDER BY round DESC LIMIT 1",
                    (who.task_id, who.attempt, row["cycle"]),
                ).fetchone()
            )
            if row is not None and row["substate"] == "reviewing"
            else None
        )
    assert row is not None
    configured = str(config.get("roles.reviewer.session"))
    given = selection.overrides(row)
    choice = selection.effective(config, given)
    if opened is not None:
        # An open round is finished (retried or answered) by the reviewer and model that opened
        # it, even when the configuration has changed since.
        recorded = loads(opened["reviewer"], {})
        if recorded.get("session") not in REMOVED:
            for key in selection.FIELDS:
                if recorded.get(key):
                    choice[key] = recorded[key]
    else:
        # A new round: the user's choice not to self-review comes before any reviewer check.
        guards.require_self_review(config, row)
        selection.validate(config, given)
    session = choice["session"]
    executable_setting = config.get("roles.reviewer.executable") if session == configured else None
    if opened is not None and session != configured:
        earlier = _read_meta(
            home.root / "runs" / str(who.task_id) / str(who.attempt) / "review",
            int(opened["round"]),
        )
        kept = (earlier or {}).get("executable")
        executable_setting = kept if isinstance(kept, str) and kept else None
    reviewer = REVIEWERS.get(session)
    if reviewer is None:
        raise TswError(
            ErrorCode.UNSUPPORTED,
            f"本版本尚未实现评审会话适配器 {session}",
            reason="reviewer_not_implemented",
        )
    resolver = EXECUTABLES.get(session, resolve_executable)
    executable = resolver(executable_setting)
    return Context(
        home=home,
        config=config,
        ledger=ledger,
        who=who,
        caller=Caller(role="worker", session_id=who.session_id, machine=machine),
        reviewer=reviewer,
        executable=executable,
        session=session,
        model=choice["model"],
        effort=choice["effort"],
        cycle=row["cycle"],
        open_round=opened["round"] if opened else None,
    )


def review_lock(home: Home, who: Identity, *, timeout: float = 0) -> FileLock:
    return FileLock(home.locks_dir / f"review-{who.task_id}-{who.attempt}.lock", timeout=timeout)


def in_progress() -> TswError:
    return rejected("本 attempt 已有一轮评审在进行，请稍后续查", reason="review_in_progress")


@contextlib.contextmanager
def review_guard(
    home: Home, who: Identity, *, observe: bool = False
) -> Generator[bool, None, None]:
    """Only the holder may launch or reconcile. Others may observe an atomic receipt."""
    lock = review_lock(home, who)
    try:
        lock.acquire()
    except TswError as exc:
        if not observe:
            raise in_progress() from exc
        yield False
        return
    try:
        yield True
    finally:
        lock.release()


def job_path(home: Home, who: Identity) -> Path:
    return home.path("runs", str(who.task_id), str(who.attempt), "review", "job.json")


def read_job(home: Home, who: Identity) -> dict[str, Any] | None:
    try:
        job = json.loads(job_path(home, who).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (ValueError, OSError) as exc:
        raise TswError(ErrorCode.UNKNOWN, "无法读取评审作业，请检查 job.json") from exc
    if not isinstance(job, dict) or job.get("protocol") != 2 or not job.get("job_id"):
        raise TswError(ErrorCode.UNKNOWN, "无法识别评审作业，请检查 job.json")
    return job


def require_no_job(ledger: Ledger, who: Identity) -> None:
    job = read_job(ledger.home, who)
    if job and job["status"] in ("starting", "running"):
        with ledger.view() as conn:
            row = conn.execute("SELECT cycle FROM tasks WHERE task_id=?", (who.task_id,)).fetchone()
        if row and row["cycle"] != job["cycle"]:
            return
        raise rejected("请用 review_status 续查本次评审", reason="review_in_progress")


def run_round(
    home: Home,
    env: Mapping[str, str],
    cwd: Path,
    *,
    head: str | None = None,
    base: str | None = None,
    notes: str | None = None,
    machine: str | None = None,
    repos: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Synchronous CLI: one new round or the open one again (E02)."""
    ctx = prepare(home, env, cwd, machine=machine)
    with review_guard(home, ctx.who):
        require_no_job(ctx.ledger, ctx.who)
        return run_locked(ctx, head=head, base=base, notes=notes, repos=repos)


def run_locked(
    ctx: Context,
    *,
    head: str | None,
    base: str | None,
    notes: str | None,
    repos: Mapping[str, Any] | None,
    expected: tuple[int, int, bool] | None = None,
    on_retry: Callable[[], None] | None = None,
) -> dict[str, Any]:
    task_id, attempt_id = str(ctx.who.task_id), str(ctx.who.attempt)
    with ctx.ledger.view() as conn:  # read again under the lock
        row = row_dict(conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone())
        attempt = row_dict(
            conn.execute(
                "SELECT * FROM attempts WHERE task_id = ? AND attempt = ?", (task_id, attempt_id)
            ).fetchone()
        )
        previous = _previous_round(conn, task_id, attempt_id)
        retry = None
        if row is not None and row["substate"] == "reviewing":  # E02: the same round again
            retry = row_dict(
                conn.execute(
                    "SELECT round, head FROM review_rounds WHERE task_id = ? AND attempt = ? "
                    "AND cycle = ? AND verdict IS NULL ORDER BY round DESC LIMIT 1",
                    (task_id, attempt_id, row["cycle"]),
                ).fetchone()
            )
        if expected is not None and row is not None:
            number = last_round_number(conn, task_id, attempt_id) + int(retry is None)
            if expected != (row["cycle"], number, retry is not None):
                raise rejected("评审周期或轮次已改变", reason="stale_round")
        if retry and row and notes is None and ctx.job_id is None:
            job = read_job(ctx.home, ctx.who)
            cycle = review_cycle(conn, task_id, attempt_id, row["cycle"])
            if (
                job
                and job["status"] == "failed"
                and job["cycle"] == row["cycle"]
                and job["number"] == retry["round"]
                and job["result"].get("outcome") == "review.failed"
                and cycle["retries"] == job["retries"] + 1
                and not conn.execute(
                    "SELECT 1 FROM judgments WHERE task_id=? AND trigger='review.unavailable' "
                    "AND status='open'",
                    (task_id,),
                ).fetchone()
            ):
                notes = job.get("notes")
        # The base each extra repository was last reviewed from in this cycle (DN039 §2).
        earlier_bases: dict[str, str] = {}
        if row is not None:
            for r in conn.execute(
                "SELECT repos FROM review_rounds WHERE task_id = ? AND attempt = ? AND cycle = ? "
                "AND repos IS NOT NULL ORDER BY round",
                (task_id, attempt_id, row["cycle"]),
            ):
                for repo, scope in loads(r["repos"], {}).items():
                    if scope.get("base"):
                        earlier_bases[str(repo)] = str(scope["base"])
    assert row is not None and attempt is not None
    if ctx.cycle != row["cycle"] or ctx.open_round != (retry["round"] if retry else None):
        raise rejected("评审周期或轮次已改变", reason="stale_round")
    if retry is None:
        guards.require_self_review(ctx.config, row)
    workdir = _workdir(ctx, row, attempt)
    is_git = git(workdir, "rev-parse", "--is-inside-work-tree") == "true"
    worktrees = _extra_worktrees(ctx, row, attempt)
    given_repos = _given_repos(ctx, worktrees, repos)
    extras: list[RepoScope] = []
    skipped: dict[str, str] = {}
    if retry is not None:
        round_no = int(retry["round"])
        started = started_data(ctx.ledger, task_id, attempt_id, round_no)
        recorded_base = started.get("base")
        for given, kept, field in (
            (head, retry["head"], "head"),
            (base, recorded_base, "base"),
        ):
            if given and (commit_id(workdir, given) if is_git else given) != kept:
                raise rejected(
                    "评审调用失败后的重试必须评审同一个范围",
                    reason="retry_scope_mismatch",
                    field=field,
                    given=given,
                    recorded=kept,
                )
        head, base = str(retry["head"]), recorded_base
        recorded_repos: dict[str, Any] = started.get("repos") or {}
        skipped = {str(k): str(v) for k, v in (started.get("repos_skipped") or {}).items()}
        for repo, scope in given_repos.items():
            kept = recorded_repos.get(repo) or {}
            wt = worktrees.get(repo)
            for field in ("head", "base"):
                named = scope.get(field)
                if named and (wt is None or commit_id(wt, named) != kept.get(field)):
                    raise rejected(
                        "评审调用失败后的重试必须评审同一个范围",
                        reason="retry_scope_mismatch",
                        repo=repo,
                        field=field,
                        given=named,
                        recorded=kept.get(field),
                    )
        # The round may have been opened with review_start directly: the recorded scope gets
        # the same check as a new one, and only verified commit IDs ever reach git.
        if is_git and (
            commit_id(workdir, head) != head or (base and commit_id(workdir, base) != base)
        ):
            return _fail(
                ctx,
                round_no,
                f"本轮落账的评审范围不是执行目录中的完整提交（head={head}，base={base}），"
                "不调用评审器",
            )
        for repo, scope in recorded_repos.items():
            wt = worktrees.get(str(repo))
            r_head, r_base = str(scope.get("head") or ""), scope.get("base")
            if (
                wt is None
                or commit_id(wt, r_head) != r_head
                or not r_base
                or commit_id(wt, str(r_base)) != r_base
            ):
                return _fail(
                    ctx,
                    round_no,
                    f"本轮落账的附加仓库 {repo} 的评审范围不是它的 worktree 中的完整提交"
                    f"（head={r_head}，base={r_base}），不调用评审器",
                )
            extras.append(RepoScope(str(repo), wt, r_head, str(r_base) if r_base else None))
    else:
        head, base = _scope(ctx, row, workdir, is_git, head=head, base=base)
        extras, skipped = _extra_scopes(ctx, worktrees, given_repos, earlier_bases)
        recorded = (
            {
                "repos": {e.repo: {"head": e.head, "base": e.base} for e in extras},
                "repos_skipped": skipped,
            }
            if worktrees
            else {}
        )
        opened = run_tool(
            ctx.ledger,
            ctx.config,
            ctx.caller,
            "review_start",
            {
                "task_id": task_id,
                "head": head,
                **({"base": base} if base else {}),
                "reviewer": {"session": ctx.session, "model": ctx.model, "effort": ctx.effort},
                **ctx.command("start"),
                "expected_version": row["version"],
                **recorded,
            },
        )
        started = opened["events"][0]["data"]
        round_no = int(started["round"])
    if retry is not None and on_retry is not None:
        on_retry()
    # The round is open: from here on every failure is recorded as a failed round.
    try:
        return _review(
            ctx,
            row,
            attempt=attempt,
            workdir=workdir,
            is_git=is_git,
            round_no=round_no,
            self_review=started.get("self_review"),
            head=head,
            base=base,
            notes=notes,
            previous=previous if previous and previous["cycle"] == row["cycle"] else None,
            superseded=previous is not None and previous["cycle"] != row["cycle"],
            retry=retry is not None,
            extras=extras,
            skipped=skipped,
        )
    except TswError as exc:
        if exc.code is ErrorCode.QUIESCED:
            raise  # the data directory refuses writes; the round is retried once it resumes
        return _fail(ctx, round_no, f"{exc.message} {json.dumps(exc.details, ensure_ascii=False)}")
    except Exception as exc:  # anything else after the round was opened ends it as failed
        return _fail(ctx, round_no, f"{type(exc).__name__}: {exc}")


def _workdir(ctx: Context, row: Mapping[str, Any], attempt: Mapping[str, Any]) -> Path:
    task_id, attempt_id = str(row["task_id"]), str(attempt["attempt"])
    workdir = Path(str(attempt["workdir"] or ctx.home.root / "work" / task_id / attempt_id))
    # A worktree the host made for the session and tsw registered (DN049 §3.2) is where its
    # commits are.
    with ctx.ledger.view() as conn:
        adopted = adopted_worktrees(conn, task_id, attempt_id)
    if adopted and adopted[0].is_dir():
        return adopted[0]
    # A repository task is reviewed in the worktree tsw made inside its execution directory
    # (CC006 §3), where its commits are.
    ws = plan(ctx.home, ctx.config, row, attempt_id, str(attempt["workdir"] or workdir))
    if ws is not None and ws.worktree is not None and ws.worktree.is_dir():
        return ws.worktree
    return workdir


def _scope(
    ctx: Context,
    row: Mapping[str, Any],
    workdir: Path,
    is_git: bool,
    *,
    head: str | None,
    base: str | None,
) -> tuple[str, str | None]:
    """The head and base of a new round, checked before the round is opened."""
    if not is_git:
        if not head:
            raise rejected(
                "执行目录不是 git 仓库：用 head 指定评审的成果标识", reason="head_missing"
            )
        return head, None
    full_head = commit_id(workdir, head or "HEAD")
    if full_head is None:
        raise rejected("head 不是执行目录中的提交", reason="invalid_head", head=head)
    if base:
        full_base = commit_id(workdir, base)
        if full_base is None:
            raise rejected("base 不是执行目录中的提交", reason="invalid_base", base=base)
        return full_head, full_base
    configured = ctx.config.get(f"repositories.{row['repo']}.base_ref")
    for candidate in (configured, *BASE_CANDIDATES):
        if not isinstance(candidate, str) or commit_id(workdir, candidate) is None:
            continue
        fork = git(workdir, "merge-base", candidate, full_head)
        if fork and fork != full_head:
            return full_head, fork
    raise rejected(
        "无法确定评审范围的起点：用 base 指定任务开始前的提交",
        reason="base_missing",
        head=full_head,
    )


def started_data(ledger: Ledger, task_id: str, attempt_id: str, round_no: int) -> dict[str, Any]:
    """The ``review.started`` data of a round: its recorded scope."""
    found: dict[str, Any] = {}
    for event in ledger.storage.read(since=0):
        if (
            event.type == "review.started"
            and event.task_id == task_id
            and event.data.get("attempt") == attempt_id
            and event.data.get("round") == round_no
        ):
            found = dict(event.data)
    return found


def _extra_worktrees(
    ctx: Context, row: Mapping[str, Any], attempt: Mapping[str, Any]
) -> dict[str, Path | None]:
    """Each extra repository of the task (DN039 §1) with its worktree ``<workdir>/<id>``, or
    None where there is no git worktree of its own there (DN039 §2)."""
    attempt_id = str(attempt["attempt"])
    recorded = str(attempt["workdir"] or ctx.home.root / "work" / str(row["task_id"]) / attempt_id)
    directory = workdir_path(ctx.home, recorded)
    found: dict[str, Path | None] = {}
    for name in guards.extra_repo_ids(row):
        repo = resolve_repository(ctx.config, name) or name
        candidate = directory / repo
        top = (
            git(candidate, "rev-parse", "--show-toplevel")
            if Path(repo).name == repo and repo not in {".", ".."} and candidate.is_dir()
            else None
        )
        found[repo] = candidate if top and _same_path(Path(top), candidate) else None
    return found


def _same_path(a: Path, b: Path) -> bool:
    def key(p: Path) -> str:
        return os.path.normcase(os.path.normpath(str(p.resolve())))

    return key(a) == key(b)


def _given_repos(
    ctx: Context, worktrees: Mapping[str, Path | None], given: Mapping[str, Any] | None
) -> dict[str, dict[str, str | None]]:
    """The ranges the worker named for extra repositories, checked before the round opens."""
    found: dict[str, dict[str, str | None]] = {}
    for name, value in (given or {}).items():
        repo = resolve_repository(ctx.config, str(name))
        if repo is None or repo not in worktrees:
            raise rejected(
                "repos 只能是本任务的附加仓库",
                reason="invalid_input",
                field="repos",
                repo=name,
                extra_repos=sorted(worktrees),
            )
        if not isinstance(value, Mapping):
            raise rejected("repos 的每一项应为对象", reason="invalid_input", repo=name)
        entry = cast("Mapping[str, Any]", value)
        if worktrees[repo] is None:
            raise rejected(
                f"附加仓库 {repo} 在执行目录中没有 worktree，不能评审",
                reason="no_worktree",
                repo=repo,
            )
        found[repo] = {
            field: (str(entry[field]) if entry.get(field) else None) for field in ("head", "base")
        }
    return found


def _extra_scopes(
    ctx: Context,
    worktrees: Mapping[str, Path | None],
    given: Mapping[str, Mapping[str, str | None]],
    earlier_bases: Mapping[str, str],
) -> tuple[list[RepoScope], dict[str, str]]:
    """The range of every extra repository a new round reviews, and the ones it does not
    (DN039 §2), checked before the round is opened."""
    scopes: list[RepoScope] = []
    skipped: dict[str, str] = {}
    for repo, wt in worktrees.items():
        if wt is None:
            skipped[repo] = "no_worktree"
            continue
        named = given.get(repo, {})
        head = commit_id(wt, named.get("head") or "HEAD")
        if head is None:
            raise rejected(
                f"head 不是附加仓库 {repo} 的 worktree 中的提交",
                reason="invalid_head",
                repo=repo,
                head=named.get("head"),
            )
        base: str | None
        if named.get("base"):
            base = commit_id(wt, named.get("base"))
            if base is None:
                raise rejected(
                    f"base 不是附加仓库 {repo} 的 worktree 中的提交",
                    reason="invalid_base",
                    repo=repo,
                    base=named.get("base"),
                )
            changes = base != head
        elif repo in earlier_bases and commit_id(wt, earlier_bases[repo]) == earlier_bases[repo]:
            # Once merged or synced with its main branch the fork point is the HEAD itself:
            # the base an earlier round of this cycle reviewed from still holds.
            base = earlier_bases[repo]
            changes = base != head
        else:
            base, changes = _fork_point(ctx, repo, wt, head)
        if not changes:
            skipped[repo] = "no_changes"
            continue
        scopes.append(RepoScope(repo, wt, head, base))
    return scopes, skipped


def _fork_point(ctx: Context, repo: str, wt: Path, head: str) -> tuple[str | None, bool]:
    """Where an extra repository's work starts, and whether the task has commits there."""
    repositories: dict[str, Any] = ctx.config.get("repositories", {}) or {}
    entry: dict[str, Any] = repositories.get(repo) or {}
    # The repository's own remote, as its worktree was made from (CC006 §3.3).
    remote = str(entry.get("remote") or "origin")
    candidates = (
        entry.get("base_ref"),
        f"{remote}/HEAD",
        f"{remote}/main",
        f"{remote}/master",
        "main",
        "master",
    )
    # The first candidate with a fork point decides, as the worktree took the first one that
    # resolves: a fork point at the HEAD means the work is already in that branch.
    for candidate in candidates:
        if not isinstance(candidate, str) or commit_id(wt, candidate) is None:
            continue
        fork = git(wt, "merge-base", candidate, head)
        if fork:
            return (fork, True) if fork != head else (None, False)
    # No candidate gave a fork point (unrelated or shallow history, git failing): the range is
    # unknown, which is not the same as having no changes.
    raise rejected(
        f"无法确定附加仓库 {repo} 的评审范围起点：用 repos.{repo}.base 指定任务开始前的提交",
        reason="base_missing",
        repo=repo,
        head=head,
    )


def _review(
    ctx: Context,
    row: Mapping[str, Any],
    *,
    attempt: Mapping[str, Any] | None = None,
    workdir: Path,
    is_git: bool,
    round_no: int,
    self_review: Mapping[str, str] | None,
    head: str,
    base: str | None,
    notes: str | None,
    previous: Mapping[str, Any] | None,
    superseded: bool,
    retry: bool,
    extras: list[RepoScope],
    skipped: Mapping[str, str],
) -> dict[str, Any]:
    task_id, attempt_id = str(ctx.who.task_id), str(ctx.who.attempt)
    review_dir = ctx.home.root / "runs" / task_id / attempt_id / "review"
    resume = None
    caps = SESSIONS.get(ctx.session)
    incremental = caps is not None and caps.incremental
    # A thread is only ever continued by the reviewer that started it: after the reviewer was
    # changed, the next round starts afresh.
    prior = loads(previous.get("reviewer"), {}) if previous else {}
    same_reviewer = prior.get("session") == ctx.session and prior.get("model") == ctx.model
    if (
        previous is not None
        and incremental
        and same_reviewer
        and ctx.config.get("review.incremental") == "resume_thread"
    ):
        resume = _thread_of(review_dir, int(previous["round"]))
    # Whoever reviews gets the last round's triage: the increment when it resumes its own
    # thread, else the full scope (a fresh thread, a reviewer without threads, another reviewer).
    carried = previous
    diffs: dict[str, str] = {}
    if ctx.session in NO_SHELL and is_git:
        diffs = _write_diffs(
            ctx,
            review_dir,
            workdir,
            round_no,
            head=head,
            base=base,
            since=str(carried["reviewed_head"]) if carried is not None else None,
            increment_only=resume is not None,
        )
    # The HEAD the previous round reviewed in each extra repository (DN039 §2): an increment
    # starts there; a repository it did not review is reviewed in full.
    earlier: dict[str, Any] = loads(carried.get("repos"), {}) or {} if carried is not None else {}
    reviewed_extras: list[dict[str, Any]] = []
    for extra in extras:
        since = (earlier.get(extra.repo) or {}).get("head")
        written: dict[str, str] = {}
        if ctx.session in NO_SHELL:
            written = _write_diffs(
                ctx,
                review_dir,
                extra.worktree,
                round_no,
                head=extra.head,
                base=extra.base,
                since=str(since) if since else None,
                increment_only=resume is not None and bool(since),
                repo=extra.repo,
            )
        reviewed_extras.append(
            {
                "repo": extra.repo,
                "worktree": extra.worktree,
                "head": extra.head,
                "base": extra.base,
                "since": str(since) if since else None,
                "diffs": written,
            }
        )
    prompt = render_request(
        ctx.home,
        ctx.config,
        row,
        workdir=workdir,
        is_git=is_git,
        round_no=round_no,
        head=head,
        base=base,
        notes=notes,
        previous=carried,
        model=ctx.model,
        effort=ctx.effort,
        superseded=superseded,
        resumed=resume is not None,
        diffs=diffs,
        extras=reviewed_extras,
        skipped=skipped,
        attempt=attempt,
    )
    request = review_dir / f"r{round_no}-request.md"
    _write(ctx.home, request, prompt)
    meta: dict[str, Any] = {
        "round": round_no,
        **({"self_review": self_review} if self_review else {}),
        "head": head,
        "base": base,
        "session": ctx.session,
        "model": ctx.model,
        "effort": ctx.effort,
        "thread_id": None,
        "model_used": None,
        "executable": ctx.executable,
        "resumed": resume,
        "retry": retry,
        "status": None,
        "error": None,
    }
    if extras or skipped:
        meta["repos"] = {
            e.repo: {"head": e.head, "base": e.base, "worktree": str(e.worktree)} for e in extras
        }
        meta["repos_skipped"] = dict(skipped)
    run, error, result = _call(
        ctx,
        prompt if ctx.session not in NO_SHELL else _pointer(ctx, round_no, request),
        workdir=workdir,
        resume=resume,
        add_dirs=[
            review_dir,
            ctx.home.root / "work" / task_id / attempt_id,
            *(e.worktree for e in extras),
        ],
    )
    meta["thread_id"] = run.thread_id if run else None
    meta["model_used"] = run.model if run else None
    meta["status"] = run.status if run else None
    return _finish(
        ctx,
        round_no,
        meta,
        raw=run.final_message if run else None,
        error=error,
        result=result,
        workdir=workdir,
        is_git=is_git,
        extras=extras,
    )


def _finish(
    ctx: Context,
    round_no: int,
    meta: dict[str, Any],
    *,
    raw: str | None,
    error: str | None,
    result: dict[str, Any] | None,
    workdir: Path,
    is_git: bool,
    extras: list[RepoScope],
) -> dict[str, Any]:
    """Record the round's outcome: ``review_complete`` with a checked result, else a failure."""
    task_id, attempt_id = str(ctx.who.task_id), str(ctx.who.attempt)
    review_dir = ctx.home.root / "runs" / task_id / attempt_id / "review"
    rel = f"runs/{task_id}/{attempt_id}/review"
    if result is not None:
        error = _check_head(result, str(meta["head"]), workdir, is_git) or _check_repos(
            result, extras
        )
        if error is not None:
            result = None
    meta["error"] = error
    _write(ctx.home, review_dir / f"r{round_no}-run.json", _dumps(meta))
    if result is None:
        if raw:
            _write(ctx.home, review_dir / f"r{round_no}-raw.txt", raw)
        return _fail(ctx, round_no, str(error))
    _write(ctx.home, review_dir / f"r{round_no}.json", _dumps(result))
    completed = run_tool(
        ctx.ledger,
        ctx.config,
        ctx.caller,
        "review_complete",
        {
            "task_id": task_id,
            "round": round_no,
            "result": result,
            "result_path": f"{rel}/r{round_no}.json",
            **ctx.command("finish"),
        },
    )
    return completed_result(completed["events"][0]["data"], result, meta)


def completed_result(
    data: Mapping[str, Any], result: Mapping[str, Any], meta: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "round": data["round"],
        "verdict": data["verdict"],
        "reviewed_head": data["reviewed_head"],
        "findings": result["findings"],
        "blocking": [f["id"] for f in data["findings"] if f["blocking"]],
        "result_path": data["result_path"],
        "thread_id": meta["thread_id"],
        **({"self_review": meta["self_review"]} if "self_review" in meta else {}),
        **({"reviewed_repos": data["reviewed_repos"]} if data.get("reviewed_repos") else {}),
    }


def _pointer(ctx: Context, round_no: int, request: Path) -> str:
    """The prompt of a reviewer that reads the request itself (CC004 §3, CP004 §3)."""
    return (
        f"你是 TaskSteward 任务 {ctx.who.task_id} 第 {round_no} 轮自评审的只读评审者。"
        f"完整读取评审请求文件 {request}（较长时分段读完），请求中列出的 diff 文件也要读，"
        "然后按请求评审。只读：不修改、不创建任何文件。"
        "最后一条回复只输出请求规定的 JSON 对象，不要输出其他文字。"
    )


def _read_meta(review_dir: Path, round_no: int) -> dict[str, Any] | None:
    try:
        meta = json.loads((review_dir / f"r{round_no}-run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def _write_diffs(
    ctx: Context,
    review_dir: Path,
    workdir: Path,
    round_no: int,
    *,
    head: str,
    base: str | None,
    since: str | None,
    increment_only: bool,
    repo: str | None = None,
) -> dict[str, str]:
    """The diffs a reviewer without a shell reads instead of running git (DN004 §3.1); an extra
    ``repo``'s go to a folder of its own, ``rK-repos/<id>/``, so that no repository ID can make
    them collide with another range's (DN039 §2)."""
    written: dict[str, str] = {}
    ranges: list[tuple[str, str]] = []
    if base and not increment_only:
        ranges.append(("full", base))
    if since and commit_id(workdir, since) == since:
        ranges.append(("increment", since))
    for key, start in ranges:
        text = git(
            workdir, "diff", "--no-color", "--no-ext-diff", "--end-of-options", start, head, "--"
        )
        if text is None:
            continue
        if repo is None:
            target = review_dir / (
                f"r{round_no}-diff.patch" if key == "full" else f"r{round_no}-diff-since.patch"
            )
        else:
            target = (
                review_dir
                / f"r{round_no}-repos"
                / repo
                / ("diff.patch" if key == "full" else "diff-since.patch")
            )
        _write(ctx.home, target, text + "\n")
        written[key] = str(target)
    return written


def _fail(ctx: Context, round_no: int, error: str) -> dict[str, Any]:
    failed = run_tool(
        ctx.ledger,
        ctx.config,
        ctx.caller,
        "review_fail",
        {"task_id": ctx.who.task_id, "round": round_no, "error": error, **ctx.command("finish")},
    )
    return {
        "ok": False,
        "round": round_no,
        "outcome": failed["events"][0]["type"],
        "error": error,
        "request_path": f"runs/{ctx.who.task_id}/{ctx.who.attempt}/review/r{round_no}-request.md",
    }


def require_worker(who: Identity) -> None:
    if who.role != "worker":
        raise rejected(
            "只有绑定到任务的 worker 会话能运行自评审", reason="role_denied", role=who.role
        )
    if who.phase != "live":
        raise rejected("attempt 不在运行状态", reason="attempt_not_live", phase=who.phase)
    if not who.cwd_consistent:
        raise rejected("会话目录与 attempt 的执行目录不一致", reason="cwd_mismatch")


def _previous_round(conn: Any, task_id: str, attempt: str) -> dict[str, Any] | None:
    """The last completed round of this attempt, with the worker's triage of its findings."""
    row = row_dict(
        conn.execute(
            "SELECT * FROM review_rounds WHERE task_id = ? AND attempt = ? AND verdict IS NOT NULL "
            "ORDER BY round DESC LIMIT 1",
            (task_id, attempt),
        ).fetchone()
    )
    if row is None:
        return None
    row["findings"] = [
        row_dict(r)
        for r in conn.execute(
            "SELECT finding_id, severity, blocking, action, reason, verification, disposition "
            "FROM findings WHERE task_id = ? AND attempt = ? AND round = ? ORDER BY finding_id",
            (task_id, attempt, row["round"]),
        )
    ]
    return row


def _thread_of(review_dir: Path, round_no: int) -> str | None:
    try:
        meta = json.loads((review_dir / f"r{round_no}-run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    thread = meta.get("thread_id") if isinstance(meta, dict) else None
    return thread if isinstance(thread, str) and thread else None


def _call(
    ctx: Context, prompt: str, *, workdir: Path, resume: str | None, add_dirs: list[Path]
) -> tuple[ReviewRun | None, str | None, dict[str, Any] | None]:
    """Run the reviewer; returns (run, error, result) with exactly one of error / result set."""
    try:
        run = ctx.reviewer(
            prompt,
            cwd=workdir,
            model=ctx.model,
            effort=ctx.effort,
            timeout_seconds=int(ctx.config.get("roles.reviewer.timeout_seconds")),
            executable=ctx.executable,
            resume_thread=resume,
            context_window=ctx.config.get("roles.reviewer.context_window"),
            add_dirs=add_dirs,
            **({"cancelled": ctx.cancelled} if ctx.cancelled else {}),
        )
    except TswError as exc:
        return None, f"{exc.message} {json.dumps(exc.details, ensure_ascii=False)}", None
    except OSError as exc:  # the reviewer process could not be started or talked to
        return None, f"{type(exc).__name__}: {exc}", None
    if run.status != "completed":
        return run, f"评审线程未正常完成（{run.status}）{run.error or ''}", None
    result, problem = _parse(run.final_message)
    return run, problem, result


def _parse(text: str | None) -> tuple[dict[str, Any] | None, str | None]:
    """The reviewer's JSON and whether it meets the output contract (DN004 §4)."""
    result = extract_json(text)
    if result is None:
        return None, "评审输出不是 JSON 对象"
    try:
        validate_result(result)
    except TswError as exc:
        detail = json.dumps(exc.details, ensure_ascii=False)
        return None, f"评审输出不满足契约：{exc.message} {detail}"
    return result, None


def _check_head(result: dict[str, Any], head: str, workdir: Path, is_git: bool) -> str | None:
    """The reviewer must name the head it was given; a Git abbreviation must resolve to it."""
    reported = str(result.get("reviewed_head") or "")
    if reported == head:
        return None
    if is_git and commit_id(workdir, reported) == head:
        result["reviewed_head"] = head
        return None
    return f"评审结果的 reviewed_head（{reported}）与本轮 HEAD（{head}）不一致"


def _check_repos(result: dict[str, Any], extras: list[RepoScope]) -> str | None:
    """The reviewer must echo each extra repository's HEAD it was given (DN039 §2)."""
    if not extras:
        result.pop("reviewed_repos", None)
        return None
    found: Any = result.get("reviewed_repos")
    echoed: Mapping[str, Any] = (
        cast("Mapping[str, Any]", found) if isinstance(found, Mapping) else {}
    )
    checked: dict[str, str] = {}
    for extra in extras:
        reported = str(echoed.get(extra.repo) or "")
        if reported != extra.head and commit_id(extra.worktree, reported) != extra.head:
            return (
                f"评审结果的 reviewed_repos 中附加仓库 {extra.repo} 的 HEAD（{reported or '缺少'}）"
                f"与本轮该仓库的 HEAD（{extra.head}）不一致"
            )
        checked[extra.repo] = extra.head
    result["reviewed_repos"] = checked
    return None


def render_request(
    home: Home,
    config: EffectiveConfig,
    task: Mapping[str, Any],
    *,
    workdir: Path,
    is_git: bool,
    round_no: int,
    head: str,
    base: str | None,
    notes: str | None,
    previous: Mapping[str, Any] | None,
    model: str | None = None,
    effort: str | None = None,
    superseded: bool = False,
    resumed: bool | None = None,
    diffs: Mapping[str, str] | None = None,
    extras: Sequence[Mapping[str, Any]] | None = None,
    skipped: Mapping[str, str] | None = None,
    attempt: Mapping[str, Any] | None = None,
) -> str:
    """The review package (DN004 §2 step 2) as one prompt.

    ``resumed`` (default: whenever there is a previous round) says the reviewer continues the
    last round's thread and reviews the increment; otherwise the previous round's triage comes
    with the full scope. ``diffs`` names the diff files written for a reviewer without a shell.
    ``extras`` are the task's extra repositories the round reviews (repo, worktree, head, base,
    the HEAD the previous round reviewed there as ``since``, and their ``diffs``) and
    ``skipped`` the ones it does not, with the reason (DN039 §2); a task without extra
    repositories gets the request it always did.
    """
    if resumed is None:
        resumed = previous is not None
    diffs = diffs or {}
    extras = extras or []
    skipped = skipped or {}
    model = model or config.get("roles.reviewer.model")
    effort = effort or config.get("roles.reviewer.effort")
    kind = str(task["kind"])
    lines: list[str] = []
    if previous is not None and resumed:
        lines.append(
            f"第 {round_no} 轮增量评审（续用上一轮线程）。不要修改任何文件，不要运行会写入的命令。"
            f"上一轮（第 {previous['round']} 轮）评审的 HEAD 是 {previous['reviewed_head']}，"
            f"现在的 HEAD 是 {head}。"
        )
    else:
        lines.append(
            f"第 {round_no} 轮评审（新线程）。你是只读评审者（{model}，{effort}）。"
            f"当前目录是任务 {task['task_id']} 的执行目录。"
            "不要修改任何文件，不要运行会写入的命令。"
        )
    if superseded:
        lines.append(
            f"需求已变更为 revision {task['revision']}：此前各轮评审针对旧需求，"
            "本轮按当前需求完整评审。"
        )
    lines += [
        "",
        f"## 任务（revision {task['revision']}，以此为准）",
        "",
        f"- 标题：{task['title']}",
        f"- 类型：{kind}",
        f"- 目标：{task['goal']}",
        "- 验收要求：",
    ]
    for i, item in enumerate(loads(task["acceptance"], []), 1):
        lines.append(f"  {i}. {item}")
    lines += ["", "## 评审范围", ""]
    if extras or skipped:
        lines += [
            f"本任务涉及多个仓库，本轮评审下列每个仓库各自的范围。主仓库 {task['repo']}"
            f"（当前目录 `{workdir}`）：",
            "",
        ]
    if previous is not None and resumed:
        lines += [
            "worker 对上一轮意见的处置：",
            *(_disposition(f) for f in previous["findings"]),
            "",
            (
                "请核对 " + _diff_ref(previous["reviewed_head"], head, diffs.get("increment"))
                if is_git
                else "请核对报告草稿与证据的变化"
            )
            + "：上述处置是否真正解决了对应问题、拒绝的理由是否成立，"
            "以及这次改动有没有引入新的问题。新意见的 id 接着上一轮编号。",
        ]
    elif is_git and base:
        lines.append(f"本任务的改动：{_diff_ref(base, head, diffs.get('full'))}。")
        stat = git(workdir, "diff", "--stat", "--end-of-options", base, head, "--")
        if stat:
            lines += ["", "```", stat, "```"]
    else:
        lines.append(f"报告草稿与证据：`{workdir}`。成果标识为 {head}。")
    if extras or skipped:
        lines += _extra_scope_lines(extras, skipped, resumed=previous is not None and resumed)
    if previous is not None and not resumed:
        earlier = (
            home.root
            / "runs"
            / str(task["task_id"])
            / str(previous.get("attempt") or "")
            / "review"
            / f"r{previous['round']}.json"
        )
        lines += [
            "",
            f"这是第 {round_no} 轮，评审者没有上一轮的上下文。上一轮（第 {previous['round']} 轮）"
            f"评审的成果是 {previous['reviewed_head']}，意见全文见 `{earlier}`，"
            "worker 对这些意见的处置：",
            *(_disposition(f) for f in previous["findings"]),
            "",
            "请完整评审，并核对上述处置是否真正解决了对应问题、拒绝的理由是否成立"
            + (
                f"（上一轮以来的改动见 `{diffs['increment']}`）"
                if diffs.get("increment")
                else ("" if is_git else "（报告草稿与证据在上一轮之后的变化）")
            )
            + "。新意见的 id 接着上一轮编号。",
        ]
    lines += [
        "",
        f"worker 的报告草稿位于 `{home.root / 'work' / str(task['task_id'])}` 下本 attempt 的"
        "目录（如有）。执行目录中的 AGENTS.md、CLAUDE.md 等仓库约定请自行只读查阅。",
    ]
    template = config.get(f"review.prompt_templates.{kind}")
    if isinstance(template, str):
        text = resolve_path(home, template).read_text(encoding="utf-8").strip()
        lines += ["", "## 评审要点", "", text]
    guided = guidance.review_sections(
        home, config, task, reviewer_model=str(model), attempt_row=attempt
    )
    if guided:
        lines += ["", guided]
    if notes:
        lines += ["", "## worker 的说明（已执行的验证等）", "", notes.strip()]
    lines += ["", "## 输出", "", OUTPUT_CONTRACT.format(head=head)]
    if extras:
        echoed = ",".join(f'"{e["repo"]}":"{e["head"]}"' for e in extras)
        lines.append(
            "本轮评审了附加仓库：JSON 另须有 "
            + f'"reviewed_repos":{{{echoed}}}'
            + "，原样填写各仓库的 HEAD；意见的 location.path 写成以仓库 ID 开头的路径"
            "（例如 `<仓库 id>/src/x.py`）。"
        )
    return "\n".join(lines) + "\n"


SKIP_TEXT = {"no_worktree": "执行目录中没有它的 worktree", "no_changes": "没有本任务的提交"}


def _extra_scope_lines(
    extras: Sequence[Mapping[str, Any]], skipped: Mapping[str, str], *, resumed: bool
) -> list[str]:
    """The request's part on each extra repository (DN039 §2)."""
    lines: list[str] = [""]
    for extra in extras:
        repo, wt, head, base = extra["repo"], extra["worktree"], extra["head"], extra["base"]
        since, written = extra.get("since"), extra.get("diffs") or {}
        lines.append(f"附加仓库 {repo}（worktree `{wt}`，HEAD {head}）：")
        if resumed and since and since == head:
            lines.append(f"- 上一轮评审的 HEAD 也是 {head}：上一轮以来没有改动。")
        elif resumed and since:
            lines.append(
                "- 请核对 "
                + _diff_ref(str(since), head, written.get("increment"), wt)
                + "：上一轮意见的处置与这次改动有没有引入新的问题。"
            )
        else:
            lines.append(
                "- 本任务的改动：" + _diff_ref(str(base), head, written.get("full"), wt) + "。"
            )
            stat = git(Path(wt), "diff", "--stat", "--end-of-options", str(base), head, "--")
            if stat:
                lines += ["", "```", stat, "```"]
            if since and since != head:
                lines.append(
                    "- 上一轮评审的 HEAD 是 "
                    + str(since)
                    + (
                        f"，上一轮以来的改动见 `{written['increment']}`。"
                        if written.get("increment")
                        else f"（{_diff_ref(str(since), head, None, wt)} 是上一轮以来的改动）。"
                    )
                )
        lines.append("")
    for repo, why in skipped.items():
        lines.append(f"附加仓库 {repo}：本轮不评审（{SKIP_TEXT.get(why, why)}）。")
    if skipped:
        lines.append("")
    lines.append("各附加仓库的 AGENTS.md 等仓库约定在它的 worktree 中，请自行只读查阅。")
    return lines


def _diff_ref(start: str, head: str, written: str | None, worktree: Any = None) -> str:
    """Where the reviewer finds a diff: a file tsw wrote, or the git command to run (in an extra
    repository's ``worktree``, DN039 §2)."""
    if written:
        return f"`{start}..{head}` 的 diff（已写入 `{written}`，只读查阅，不运行命令）"
    if worktree is not None:
        # Quoted as the reviewer's shell reads it back (a data directory may contain spaces or
        # quotes): Codex runs its commands in PowerShell on Windows, a POSIX shell elsewhere.
        from tsw.cli import terminal_quote  # noqa: PLC0415  (the command line imports this module)

        where = terminal_quote(str(worktree).replace("\\", "/"), powershell=os.name == "nt")
        return f"`git -C {where} diff {start}..{head}`"
    return f"`git diff {start}..{head}`"


def _disposition(finding: Mapping[str, Any]) -> str:
    text = f"- {finding['finding_id']}（{finding['severity']}）：{finding['action'] or '未处置'}"
    if finding["reason"]:
        text += f"；理由：{finding['reason']}"
    if finding["verification"]:
        text += f"；验证：{finding['verification']}"
    return text


OUTPUT_CONTRACT = (
    "只输出一个 JSON 对象，不要输出其他文字："
    '{{"verdict":"' + "|".join(VERDICTS) + '","summary":"...","reviewed_head":"{head}",'
    '"findings":[{{"id":"F1","severity":"' + "|".join(SEVERITIES) + '",'
    '"category":"' + "|".join(CATEGORIES) + '",'
    '"location":{{"path":"...","line":0}},"claim":"...","evidence":"...","suggestion":"...",'
    '"acceptance_item":"..."}}],"unverified":["..."]}}。'
    "reviewed_head 原样填写 {head}。evidence 必须指向可核实的位置或命令输出，"
    "没有证据的推测只能是 info；无法评审（例如缺材料）时 verdict 为 blocked。"
)


def _write(home: Home, path: Path, text: str) -> None:
    with FsStorage(home).writer():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        tmp.replace(path)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"
