"""The update on closing Claude app as the Dashboard service runs it (DN006 §9.8.3, CC006 §11.6;
T398): the watcher, after the app has exited, runs ``tsw host update --auto`` in a child process
on a product installed by ``tsw setup``.

Claude Code's plugin commands, the user ``Path``, Task Scheduler and the process table are
stand-ins, and the ``gh`` stand-in reports the CI of the new commit (simulated); the pull, the run
of the pulled version, the rerun install, the render, the rollback with ``git reset --keep``, the
ledger, ``tsw-home.json`` and the SessionStart hook are real.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.component.test_terminal_update import FakeGh
from tests.setup_harness import fake_claude, git, make_product, run_setup, setup_env, write_answers
from tests.support import slack
from tsw.home import Home, read_marker
from tsw.host import auto_update as au
from tsw.host import dashboard_service as ds
from tsw.locks import FileLock
from tsw.storage.fs import FsStorage

UC = "UC-HOST-013"
SLUG = "https://github.com/acme/task-steward.git"
GREEN = [{"name": "CI", "status": "completed", "conclusion": "success", "url": "u"}]


@dataclass
class Installed:
    product: Path
    home: Path
    upstream: Path
    env: dict[str, str]
    gh: FakeGh
    before: str

    def push(self, change: Callable[[Path], None], message: str = "T903 change") -> str:
        change(self.upstream)
        git(self.upstream, "commit", "-q", "-am", message)
        git(self.upstream, "push", "-q", "origin", "main")
        return git(self.upstream, "rev-parse", "HEAD")

    def watcher(self) -> au.Watcher:
        lines: list[str] = []
        found = au.Watcher(Home(root=self.home), self.env, repo=self.product, python=sys.executable)
        found.log = lines.append
        found.lines = lines  # type: ignore[attr-defined]
        return found

    def last(self) -> dict[str, Any]:
        return read_marker(self.home)["auto_update"]

    def event(self, sequence: int) -> dict[str, Any]:
        found = next(e for e in FsStorage(Home(root=self.home)).read() if e.sequence == sequence)
        return dict(found.data)

    def tsw(self, *args: str, **extra: str) -> tuple[int, list[dict[str, Any]], str]:
        proc = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(self.product / "plugin" / "bin" / "tsw_launch.py"),
                *args,
            ],
            input=extra.pop("stdin", ""),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**self.env, **extra},
            cwd=str(self.home),
            timeout=slack(600),
            check=False,
        )
        found = [
            json.loads(line)
            for line in (proc.stdout + "\n" + proc.stderr).splitlines()
            if line.startswith("{")
        ]
        return proc.returncode, found, proc.stdout + proc.stderr


@pytest.fixture
def installed(tmp_path: Path) -> Installed:
    """A product installed by ``tsw setup``, the Dashboard service's task, and ``origin``."""
    product, claude = make_product(tmp_path), fake_claude(tmp_path)
    home = tmp_path / "data"
    env = setup_env(tmp_path)
    code, out, text = run_setup(
        product,
        "install",
        "--answers",
        str(write_answers(tmp_path, home)),
        "--claude",
        str(claude),
        "--no-browser",
        env=env,
    )
    assert code == 0 and out, text
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(product), str(bare)], check=True)
    git(product, "remote", "add", "origin", SLUG)
    git(product, "config", f"url.{bare.as_posix()}.insteadOf", SLUG)
    git(product, "fetch", "-q", "origin")
    upstream = tmp_path / "upstream"
    subprocess.run(["git", "clone", "-q", str(bare), str(upstream)], check=True)
    # The Dashboard service's task as the install registers it: the install's own check that
    # the service answers needs a real Task Scheduler (the stand-in starts nothing).
    key = ds.home_key(Home(root=home))
    code, output = ds._register(Home(root=home), env, key)  # pyright: ignore[reportPrivateUsage]
    assert code == 0, output
    assert ds.task_current(env, key) is True  # registered with the repeating trigger
    return Installed(
        product, home, upstream, env, FakeGh(tmp_path, env), git(product, "rev-parse", "HEAD")
    )


def _skill_change(repo: Path) -> None:
    skill = repo / "tsw" / "host" / "orchestrate_skill.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "\n", encoding="utf-8")


def _schtasks_calls(env: dict[str, str]) -> list[list[str]]:
    path = Path(env["TSW_STATE_DIR"]) / "fake-schtasks.json"
    return json.loads(path.read_text(encoding="utf-8"))["calls"]


@pytest.mark.use_case(UC)
def test_closing_the_app_updates_tsw_and_the_main_session_is_told(installed: Installed) -> None:
    target = installed.push(_skill_change)
    installed.gh.set({target: GREEN})
    ended = len([c for c in _schtasks_calls(installed.env) if c[:1] == ["/End"]])
    watcher = installed.watcher()
    assert watcher.after_close() is True, watcher.lines  # type: ignore[attr-defined]
    assert git(installed.product, "rev-parse", "HEAD") == target
    found = installed.last()
    assert found["outcome"] == "updated", found
    assert (found["from"], found["to"], found["announced_at"]) == (installed.before, target, None)
    marker = read_marker(installed.home)
    assert marker["rendered"]["commit"] == target
    assert marker["updated"]["via"] == "auto"
    # The service restarts by exiting (Task Scheduler's repeating trigger starts it again): the
    # update never ends the task, which would end the update's own process (CC006 §11.6).
    assert len([c for c in _schtasks_calls(installed.env) if c[:1] == ["/End"]]) == ended
    code, out, text = installed.tsw("host", "update-plan", "--json")
    assert code == 0, text
    last = out[-1]["state"]["last_update"]
    assert last["sequence"] == found["sequence"] and last["via"] == "auto"
    # The service still serving the old code is not a step left over (review r1 F4).
    performed = installed.event(found["sequence"])
    assert "dashboard_restart" not in performed.get("pending", []), performed
    assert "更新后仍待做" not in performed.get("notes", "")
    assert "Dashboard 服务在本次更新结束后自己重启" in performed.get("notes", "")
    assert installed.event(found["sequence"]).get("failed") is None
    # The main session holding the lease is told once, at its start.
    code, out, text = installed.tsw(
        "guard",
        "SessionStart",
        stdin=json.dumps({"cwd": str(installed.home)}),
        CLAUDE_CODE_HOST_SESSION_ID="orch-1",
    )
    assert code == 0, text
    told = out[-1]["hookSpecificOutput"]["additionalContext"]
    assert "已自动更新 tsw" in told and target[:12] in told
    code, out, text = installed.tsw(
        "guard",
        "SessionStart",
        stdin=json.dumps({"cwd": str(installed.home)}),
        CLAUDE_CODE_HOST_SESSION_ID="orch-1",
    )
    assert code == 0 and "已自动更新 tsw" not in text, text


def _broken_render(repo: Path) -> None:
    path = repo / "tsw" / "host" / "self_update.py"
    text = path.read_text(encoding="utf-8")
    anchor = '    """What ``tsw host render`` does (DN006 §6.2, §9.9)."""\n'
    assert anchor in text
    broken = anchor + '    raise OSError("render broken in this version")\n'
    path.write_text(text.replace(anchor, broken), encoding="utf-8")


@pytest.mark.use_case(UC)
def test_a_new_version_whose_render_fails_is_rolled_back(installed: Installed) -> None:
    target = installed.push(_broken_render)
    installed.gh.set({target: GREEN})
    watcher = installed.watcher()
    assert watcher.after_close() is True, watcher.lines  # type: ignore[attr-defined]
    found = installed.last()
    assert found["outcome"] == "rolled_back", (found, watcher.lines)  # type: ignore[attr-defined]
    assert "render" in found["reason"] and "失败的更新记在账本序号" in found["notes"]
    # The old version is back and rendered again by its own code.
    assert git(installed.product, "rev-parse", "HEAD") == installed.before
    assert git(installed.product, "status", "--porcelain", "--untracked-files=no") == ""
    marker = read_marker(installed.home)
    assert marker["rendered"]["commit"] == installed.before
    code, out, text = installed.tsw("host", "update-plan", "--json")
    assert code == 0, text
    last = out[-1]["state"]["last_update"]
    assert last["sequence"] == found["sequence"] and last["to"] == installed.before
    # The old code rendered again although the new render never moved its record (review r1,
    # Copilot): the render may have stopped part way.
    assert "render" in installed.event(found["sequence"])["actions"]


@pytest.mark.use_case(UC)
def test_a_commit_whose_ci_has_not_passed_is_left_for_the_next_close(
    installed: Installed,
) -> None:
    target = installed.push(_skill_change)
    installed.gh.set({target: [{"name": "CI", "status": "in_progress", "conclusion": ""}]})
    watcher = installed.watcher()
    assert watcher.after_close() is False
    found = installed.last()
    assert found["outcome"] == "skipped" and found["to"] == target, found
    assert "CI" in found["reason"]
    assert git(installed.product, "rev-parse", "HEAD") == installed.before


@pytest.mark.use_case(UC)
def test_an_update_already_running_holds_off_the_automatic_one(installed: Installed) -> None:
    target = installed.push(_skill_change)
    installed.gh.set({target: GREEN})
    key = ds.home_key(Home(root=installed.home))
    lock = FileLock(ds.state_dir(installed.env) / f"update-{key}.lock", timeout=0)
    lock.acquire()  # the terminal's tsw host update
    try:
        watcher = installed.watcher()
        assert watcher.after_close() is False
    finally:
        lock.release()
    found = installed.last()
    assert found["outcome"] == "skipped" and "另一个 tsw 更新正在进行" in found["reason"], found
    assert git(installed.product, "rev-parse", "HEAD") == installed.before


@pytest.mark.use_case(UC)
def test_finishing_a_cut_short_run_leaves_the_checkout_to_an_update_holding_the_lock(
    installed: Installed,
) -> None:
    """Review r1 F6: the run cut short had pulled; the terminal's update now holds the lock and
    finishes the job, so the resumed run neither updates nor puts the old commit back."""
    target = installed.push(_skill_change)
    git(installed.product, "fetch", "-q", "origin")
    git(installed.product, "merge", "-q", "--ff-only", "origin/main")
    key = ds.home_key(Home(root=installed.home))
    marker = au.marker_path(installed.env, key)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"from": installed.before, "to": target}), encoding="utf-8")
    lock = FileLock(ds.state_dir(installed.env) / f"update-{key}.lock", timeout=0)
    lock.acquire()
    try:
        watcher = installed.watcher()
        assert watcher.resume() is True
    finally:
        lock.release()
    found = installed.last()
    assert found["outcome"] == "skipped" and "另一个 tsw 更新正在进行" in found["reason"], found
    assert git(installed.product, "rev-parse", "HEAD") == target  # not reset
    assert not marker.exists()


@pytest.mark.use_case(UC)
def test_a_rollback_cut_short_is_restored_when_the_service_starts_again(
    installed: Installed,
) -> None:
    """Review r1 (Copilot): HEAD back at the start does not mean the restore ran."""
    target = installed.push(_skill_change)
    installed.gh.set({target: GREEN})
    assert installed.watcher().after_close() is True
    assert read_marker(installed.home)["rendered"]["commit"] == target
    # Cut short right after git reset --keep: the render and plugin copy still the new one's.
    git(installed.product, "reset", "-q", "--keep", installed.before)
    key = ds.home_key(Home(root=installed.home))
    marker = au.marker_path(installed.env, key)
    marker.write_text(
        json.dumps(
            {"from": installed.before, "to": target, "phase": "rollback", "why": "render 失败"}
        ),
        encoding="utf-8",
    )
    watcher = installed.watcher()
    assert watcher.resume() is True
    found = installed.last()
    assert found["outcome"] == "rolled_back" and found["reason"] == "render 失败", found
    assert read_marker(installed.home)["rendered"]["commit"] == installed.before
    assert git(installed.product, "rev-parse", "HEAD") == installed.before
    assert not marker.exists()
