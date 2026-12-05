"""The data directory ``TSW_HOME`` (DN001 §6.1, DN015 §1–§2).

The data directory is separate from the product repository. It is located in this order:
a data directory that claims the sessions working inside it (``claim_sessions`` in its
``tsw-home.json``, set with ``tsw init --claim-sessions``) when the current directory, the
session's, is in it; the ``TSW_HOME`` environment variable; the path recorded in
``<repo>/.local/tsw-home``; finally ``~/.tsw``.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from collections.abc import Generator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from tsw import __version__
from tsw.errors import rejected
from tsw.events import utc_now
from tsw.locks import FileLock

HOME_VERSION = 1
MARKER = "tsw-home.json"
# Where the product repository records its data directory, relative to the repository.
POINTER = ".local/tsw-home"
LAYOUT = (
    "config",
    "config/prompts",
    "todo",
    "ledger/events",
    "ledger/imported",
    "runs",
    "outbox",
    "legacy",
    "work",
    "views",
    "cache",
    "cache/checkpoints",
    "locks",
)
# Directories that only tsw writes (DN015 §4) and that a backup copies (DN015 §5).
BACKED_UP = ("ledger", "runs", "todo", "config", "outbox", "legacy")


def workdir_path(home: Home, recorded: str) -> Path:
    """An execution directory as recorded in the ledger; relative ones are in the data directory."""
    path = Path(recorded).expanduser()
    return path if path.is_absolute() else home.root / path


def same_dir(home: Home, a: str, b: str) -> bool:
    """Whether two recorded execution directories name the same place."""

    def key(value: str) -> str:
        return os.path.normcase(os.path.normpath(str(workdir_path(home, value))))

    return key(a) == key(b)


def claiming_home(start: Path) -> Path | None:
    """The nearest data directory around ``start`` that claims the sessions working in it.

    A Claude Code session gets ``TSW_HOME`` from the user's settings, the same for every
    session; a folder can only change it with settings of its own, and a folder with its own
    settings asks for trust again (decision 0003). A data directory that sets
    ``claim_sessions`` in its marker is used by every session working inside it instead, with
    no settings file in the session's folder. The real data directory does not need it: its
    sessions already get it from ``TSW_HOME``.
    """
    for folder in (start, *start.parents):
        marker = folder / MARKER
        try:
            raw: Any = json.loads(_read_text_when_free(marker))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict) and cast("dict[str, Any]", raw).get("claim_sessions") is True:
            return folder
        return None  # the nearest data directory decides, even when it does not claim
    return _claimed_worktree(start)


CLAIM_FILE = "tsw-claim"


def _claimed_worktree(start: Path) -> Path | None:
    """The data directory a worktree a host made outside it names (DN049 §3.2): tsw writes
    ``<the worktree's own git directory>/tsw-claim`` when it adopts the worktree. It is outside
    the working tree and never committed. It counts only when that data directory claims its
    sessions; the ledger decides who the session is (an unregistered worktree's session is no
    worker)."""
    for folder in (start, *start.parents):
        dot_git = folder / ".git"
        if dot_git.is_dir():
            return None  # a main checkout, not a worktree
        if not dot_git.is_file():
            continue
        try:
            first = dot_git.read_text(encoding="utf-8").splitlines()[0]
        except (OSError, IndexError, UnicodeDecodeError):
            return None
        if not first.startswith("gitdir:"):
            return None
        git_dir = Path(first[len("gitdir:") :].strip())
        if not git_dir.is_absolute():
            git_dir = folder / git_dir
        try:
            named = Path((git_dir / CLAIM_FILE).read_text(encoding="utf-8").strip())
            raw: Any = json.loads(_read_text_when_free(named / MARKER))
        except (OSError, ValueError):
            return None
        claims = isinstance(raw, dict) and cast("dict[str, Any]", raw).get("claim_sessions")
        return named if claims is True else None
    return None


def resolve_home(
    env: Mapping[str, str] | None = None,
    repo_root: Path | None = None,
    cwd: Path | None = None,
) -> Path:
    return locate_home(env, repo_root, cwd)[0]


def locate_home(
    env: Mapping[str, str] | None = None,
    repo_root: Path | None = None,
    cwd: Path | None = None,
) -> tuple[Path, str]:
    """The data directory and the rule that found it: ``claim_sessions``, ``TSW_HOME``,
    ``.local/tsw-home`` or ``default``."""
    environ = os.environ if env is None else env
    # The session's directory: the host starts the MCP server and hooks in it (CC011), the
    # same directory the MCP server resolves the session's identity with.
    claimed = claiming_home((cwd or Path.cwd()).resolve())
    if claimed is not None:
        return claimed, "claim_sessions"
    explicit = environ.get("TSW_HOME")
    if explicit:
        return Path(explicit).expanduser(), "TSW_HOME"
    if repo_root is not None:
        pointer = repo_root / POINTER
        if pointer.is_file():
            recorded = pointer.read_text(encoding="utf-8").strip()
            if recorded:
                return Path(recorded).expanduser(), POINTER
    return Path("~/.tsw").expanduser(), "default"


def remember_home(repo_root: Path, root: Path) -> Path:
    """Record ``root`` as the product repository's data directory (``tsw init --remember``):
    a terminal without ``TSW_HOME`` then finds it (DN015 §1)."""
    pointer = repo_root / POINTER
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text(f"{root.resolve()}\n", encoding="utf-8")
    return pointer


@dataclass(frozen=True)
class Home:
    root: Path

    def path(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)

    @property
    def ledger_dir(self) -> Path:
        return self.root / "ledger" / "events"

    @property
    def locks_dir(self) -> Path:
        return self.root / "locks"

    @property
    def cache_dir(self) -> Path:
        return self.root / "cache"


# Windows refuses to open a file while another process replaces it, and to replace a file another
# process has open: both last a moment (the Dashboard service writes tsw-home.json while a hook
# reads it, T398), so both wait that long.
_MARKER_WAIT_SECONDS = 5.0
_MARKER_LOCK_SECONDS = 30.0
_UNCHANGED = "\0unchanged"


def _read_text_when_free(path: Path) -> str:
    deadline = time.monotonic() + _MARKER_WAIT_SECONDS
    while True:
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def read_marker(root: Path) -> dict[str, Any]:
    marker = root / MARKER
    try:
        raw = json.loads(_read_text_when_free(marker))
    except FileNotFoundError as exc:
        raise rejected("不是 TaskSteward 数据目录（缺少 tsw-home.json）", path=str(root)) from exc
    except json.JSONDecodeError as exc:
        raise rejected("tsw-home.json 不是合法的 JSON", path=str(marker)) from exc
    if not isinstance(raw, dict):
        raise rejected("tsw-home.json 格式错误", path=str(marker))
    return raw  # pyright: ignore[reportUnknownVariableType]


def open_home(root: Path) -> Home:
    marker = read_marker(root)
    version = marker.get("home_version")
    if version != HOME_VERSION:
        raise rejected(
            "数据目录版本不受支持，请升级 tsw 或迁移数据目录",
            path=str(root),
            home_version=version,
            supported=HOME_VERSION,
        )
    return Home(root)


def init_home(root: Path, slots: Mapping[str, str] | None = None) -> tuple[Home, bool]:
    """Create the data directory layout. Returns ``(home, created)``; idempotent.

    A data directory without the worker instructions every brief starts with gets them,
    rendered for its host (``slots``, DN049 §3.5; DN012 §2); keeping them current is
    ``tsw host render``'s job.
    """
    from tsw.roles import ensure_roles  # noqa: PLC0415  (roles writes through storage.fs)

    if (root / MARKER).exists():
        home = open_home(root)
        for rel in LAYOUT:
            (root / rel).mkdir(parents=True, exist_ok=True)
        ensure_roles(root, slots)
        return home, False
    if root.exists() and any(root.iterdir()):
        raise rejected("目录非空且不是 TaskSteward 数据目录，拒绝初始化", path=str(root))
    for rel in LAYOUT:
        (root / rel).mkdir(parents=True, exist_ok=True)
    marker: dict[str, Any] = {
        "home_version": HOME_VERSION,
        "created_at": utc_now(),
        "created_by": f"tsw {__version__}",
    }
    _write_marker(root, marker)
    ensure_roles(root, slots)
    return Home(root), True


@contextlib.contextmanager
def _changing_marker(root: Path) -> Generator[dict[str, Any], None, None]:
    """Read, change and write ``tsw-home.json`` under a lock across processes: the Dashboard
    service's watcher and the commands and hooks write it at once (T398 review r4). The caller's
    changes to the yielded dict are written when it returns normally; ``_UNCHANGED`` in it skips
    the write."""
    with FileLock(root / "locks" / "tsw-home.lock", timeout=_MARKER_LOCK_SECONDS):
        marker: dict[str, Any] = json.loads(_read_text_when_free(root / MARKER))
        yield marker
        if not marker.pop(_UNCHANGED, False):
            _write_marker(root, marker)


def record_product_repo(home: Home, repo: Path) -> None:
    """Remember where the product repository is, for a plugin launched from Claude's cache."""
    value = str(repo.resolve())
    with _changing_marker(home.root) as marker:
        if marker.get("product_repo") == value:
            marker[_UNCHANGED] = True
        marker["product_repo"] = value


def record_render(home: Home, rendered: dict[str, Any] | None) -> None:
    """Remember the product commit ``host render`` last rendered (DN030 §2): the self-update's
    starting point. Optional; an unknown commit (no git) is not recorded."""
    if not rendered:
        return
    with _changing_marker(home.root) as marker:
        marker["rendered"] = rendered


def record_update(home: Home, updated: dict[str, Any]) -> None:
    """Remember the last ``tsw host update`` run in a terminal (DN031, T367): where the
    main session's verification continues. Optional; ``update-plan`` reports it."""
    with _changing_marker(home.root) as marker:
        marker["updated"] = updated


def record_auto_update(home: Home, outcome: dict[str, Any]) -> None:
    """Remember the last update on closing the host app (DN033, T398): its outcome
    (``updated``, ``skipped``, ``rolled_back``, ``rollback_failed``), and whether the main
    session's SessionStart has told it (``announced_at``). Optional."""
    with _changing_marker(home.root) as marker:
        marker["auto_update"] = outcome


def announce_auto_update(home: Home) -> dict[str, Any] | None:
    """The last update on closing the host app not yet told, marked told in the same step (a new
    outcome the watcher writes meanwhile is never overwritten); None when there is none."""
    with _changing_marker(home.root) as marker:
        found: Any = marker.get("auto_update")
        if not isinstance(found, dict) or cast("dict[str, Any]", found).get("announced_at"):
            marker[_UNCHANGED] = True
            return None
        last = cast("dict[str, Any]", found)
        marker["auto_update"] = {**last, "announced_at": utc_now()}
        return last


def mark_update_verified(home: Home, to: str, sequence: int | None) -> None:
    """The main session verified the update to ``to`` (``update_record``): the terminal
    update's record, when it is the one to that commit, says so (DN031, T367)."""
    with _changing_marker(home.root) as marker:
        updated: Any = marker.get("updated")
        record = cast("dict[str, Any]", updated) if isinstance(updated, dict) else {}
        target = str(record.get("to") or "")
        if not target or not (target.startswith(to) or to.startswith(target)):
            marker[_UNCHANGED] = True
            return
        record["verified"] = True
        record["verified_sequence"] = sequence


def claim_sessions(home: Home) -> None:
    """Let every session working inside this data directory use it (``claiming_home``)."""
    with _changing_marker(home.root) as marker:
        if marker.get("claim_sessions") is True:
            marker[_UNCHANGED] = True
        marker["claim_sessions"] = True


def _write_marker(root: Path, marker: dict[str, Any]) -> None:
    # A temporary file of this writer's own: the service's watcher and a command can write at once.
    tmp = root / f"{MARKER}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(marker, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    deadline = time.monotonic() + _MARKER_WAIT_SECONDS
    try:
        while True:
            try:
                tmp.replace(root / MARKER)
                return
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
    finally:
        tmp.unlink(missing_ok=True)


def record_host(home: Home, host: str, defaults: Mapping[str, Any] | None = None) -> None:
    """A new data directory's main host (``tsw init --host``, DN049 §3.7): written into its
    configuration with the host's own defaults (its session adapters for the roles, the
    capability settings it needs) when it has none yet; an existing configuration is left as it
    is."""
    path = home.root / "config" / "task-steward.json"
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _merged(
        {"version": 1}, _merged(dict(defaults or {}), {"plugins": {"host_integration": host}})
    )
    text = json.dumps(data, ensure_ascii=False, indent=2)
    path.write_text(f"{text}\n", encoding="utf-8")


def _merged(base: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = dict(base)
    for key, value in over.items():
        found = out.get(key)
        if isinstance(found, dict) and isinstance(value, dict):
            out[key] = _merged(cast("dict[str, Any]", found), cast("dict[str, Any]", value))
        else:
            out[key] = value
    return out
