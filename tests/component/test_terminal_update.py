"""``tsw host update`` on real git, ledger and files (DN006 §9.8.1, CC006 §11.5; T367).

``gh`` is the stand-in ``tests/fixtures/fake_gh.py`` (simulated); git, the ledger, the data
directory and the user settings are real, in the test's directories.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.codex_harness import FakeCodex, codex_harness
from tests.machine_harness import Harness
from tsw.errors import TswError
from tsw.home import Home, read_marker, record_render
from tsw.host import codex_host
from tsw.host import dashboard_service as ds
from tsw.host import render as host_render
from tsw.host import self_update as su
from tsw.host import update_plan as up
from tsw.host.claude_code import AUTO_MODE_RULES
from tsw.storage.fs import FsStorage

UC = "UC-HOST-010"
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}
SLUG = "https://github.com/acme/product.git"


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", *args],
        capture_output=True,
        text=True,
        env={**os.environ, **GIT_ENV},
        check=True,
    )
    return proc.stdout.strip()


def _commit(repo: Path, files: dict[str, str], subject: str) -> str:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", subject)
    return _git(repo, "rev-parse", "HEAD")


class Remote:
    """A bare ``origin`` reached as ``github.com/acme/product`` (``insteadOf``), a checkout of it
    on ``main`` and a second clone that pushes new commits upstream."""

    def __init__(self, tmp_path: Path) -> None:
        self.bare = tmp_path / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.bare)], check=True)
        self.upstream = tmp_path / "upstream"
        subprocess.run(["git", "clone", "-q", str(self.bare), str(self.upstream)], check=True)
        _git(self.upstream, "checkout", "-q", "-b", "main")
        self.first = _commit(self.upstream, {"tsw/ledger.py": "x = 1\n"}, "first")
        _git(self.upstream, "push", "-q", "origin", "main")
        self.checkout = tmp_path / "checkout"
        subprocess.run(["git", "clone", "-q", str(self.bare), str(self.checkout)], check=True)
        _git(self.checkout, "config", "remote.origin.url", SLUG)
        _git(self.checkout, "config", f"url.{self.bare.as_posix()}.insteadOf", SLUG)

    def push(self, files: dict[str, str], subject: str) -> str:
        commit = _commit(self.upstream, files, subject)
        _git(self.upstream, "push", "-q", "origin", "main")
        return commit

    def head(self) -> str:
        return _git(self.checkout, "rev-parse", "HEAD")


class FakeGh:
    def __init__(self, tmp_path: Path, env: dict[str, str]) -> None:
        folder = tmp_path / "gh-bin"
        folder.mkdir()
        script = FIXTURES / "fake_gh.py"
        (folder / "gh.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        self.config = tmp_path / "gh.json"
        self.log = tmp_path / "gh.log"
        # Only the stand-in's fake tokens reach gh: none inherited from the machine (PR #98).
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"):
            env.pop(key, None)
        env["FAKE_GH_CONFIG"] = str(self.config)
        env["FAKE_GH_LOG"] = str(self.log)
        env["PATH"] = os.pathsep.join([str(folder), env.get("PATH", "")])
        self.set()

    def set(
        self,
        runs: dict[str, list[dict[str, Any]]] | None = None,
        *,
        active: str = "work_user",
        fail: str | None = None,
    ) -> None:
        hosts = {
            "github.com": [
                {"login": "work_user", "active": active == "work_user", "state": "success"},
                {"login": "acme", "active": active == "acme", "state": "success"},
            ]
        }
        config: dict[str, Any] = {
            "hosts": hosts,
            "tokens": {"acme": "tok-acme", "other": "tok-other"},
        }
        config["runs"] = runs or {}
        if fail:
            config["fail"] = fail
        self.config.write_text(json.dumps(config), encoding="utf-8")

    def calls(self) -> list[dict[str, Any]]:
        if not self.log.is_file():
            return []
        return [json.loads(line) for line in self.log.read_text("utf-8").splitlines()]


def _runs(commit: str, *conclusions: str, status: str = "completed") -> dict[str, Any]:
    return {
        commit: [
            {"name": f"CI {n}", "status": status, "conclusion": c, "url": f"https://x/{n}"}
            for n, c in enumerate(conclusions)
        ]
    }


@pytest.fixture
def env() -> dict[str, str]:
    return dict(os.environ)


@pytest.fixture
def remote(tmp_path: Path) -> Remote:
    return Remote(tmp_path)


@pytest.fixture
def gh(tmp_path: Path, env: dict[str, str]) -> FakeGh:
    return FakeGh(tmp_path, env)


# ---------------------------------------------------------------------- pulling


@pytest.mark.use_case(UC)
def test_pull_fast_forwards_once_the_targets_ci_passed(
    remote: Remote, gh: FakeGh, env: dict[str, str]
) -> None:
    target = remote.push({"tsw/ledger.py": "x = 2\n"}, "second")
    gh.set(_runs(target, "success", "skipped"))
    seen: list[str] = []
    pulled = su.pull(remote.checkout, env, before_merge=seen.append)
    assert pulled["pulled"] and (pulled["from"], pulled["to"]) == (remote.first, target)
    assert pulled["ci"]["ok"] and pulled["ci"]["repository"] == "github.com/acme/product"
    assert seen == [target] and remote.head() == target
    # The owner's account reads the CI; its token only went into that one gh call (gh-account).
    run_list = [c for c in gh.calls() if c["args"][:2] == ["run", "list"]]
    assert run_list[0]["args"][-4:-2] == ["-R", "github.com/acme/product"]
    assert run_list[0]["token"] == "tok-acme"


@pytest.mark.use_case(UC)
def test_the_active_or_given_account_reads_the_ci(
    remote: Remote, gh: FakeGh, env: dict[str, str]
) -> None:
    target = remote.push({"a.txt": "a\n"}, "second")
    gh.set(_runs(target, "success"), active="acme")
    assert su.ci_state(remote.checkout, env, target)["ok"]
    assert gh.calls()[-1]["token"] is None  # the active account: no token passed
    assert su.ci_state(remote.checkout, env, target, gh_user="other")["ok"]
    assert gh.calls()[-1]["token"] == "tok-other"
    su.ci_state(remote.checkout, env, target, gh_user="nobody")
    assert gh.calls()[-1]["token"] == "none"  # fails rather than falls back to the active one


@pytest.mark.use_case(UC)
@pytest.mark.parametrize(
    "case",
    [
        ([("failure",)], None, "failure"),
        ([("success",), ("cancelled",)], None, "failure"),
        ([("success", "in_progress")], None, "in_progress"),
        ([], None, "none"),
        ([], "HTTP 404: Not Found", "unknown"),
    ],
)
def test_pull_stops_unless_the_ci_passed(
    remote: Remote,
    gh: FakeGh,
    env: dict[str, str],
    case: tuple[list[tuple[str, ...]], str | None, str],
) -> None:
    runs, fail, conclusion = case
    target = remote.push({"a.txt": "a\n"}, "second")
    found: list[dict[str, Any]] = []
    for n, item in enumerate(runs):
        status = "completed" if len(item) == 1 else item[1]
        found.append({"name": f"r{n}", "status": status, "conclusion": item[0], "url": "u"})
    gh.set({target: found}, fail=fail)
    with pytest.raises(TswError) as stopped:
        su.pull(remote.checkout, env)
    assert stopped.value.details["reason"] == "ci_not_passed"
    assert stopped.value.details["ci"]["conclusion"] == conclusion
    assert "--allow-ci-failure" in stopped.value.message
    assert remote.head() == remote.first  # nothing changed
    # --allow-ci-failure pulls anyway (the other checks stay).
    pulled = su.pull(remote.checkout, env, allow_ci_failure=True)
    assert pulled["pulled"] and remote.head() == target
    assert pulled["ci"]["conclusion"] == conclusion


@pytest.mark.use_case(UC)
def test_pull_without_gh_stops_and_names_the_ways_out(
    remote: Remote, env: dict[str, str], tmp_path: Path
) -> None:
    remote.push({"a.txt": "a\n"}, "second")
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    git_dir = Path(
        subprocess.run(
            ["where", "git"], capture_output=True, text=True, check=True
        ).stdout.splitlines()[0]
    ).parent
    no_gh = {**env, "PATH": os.pathsep.join([str(empty), str(git_dir)])}
    with pytest.raises(TswError) as stopped:
        su.pull(remote.checkout, no_gh)
    assert stopped.value.details["ci"]["error"] == "找不到 gh 命令"
    assert "--gh-user" in stopped.value.message and remote.head() == remote.first


@pytest.mark.use_case(UC)
def test_pull_stops_on_a_dirty_checkout_another_branch_or_no_fast_forward(
    remote: Remote, gh: FakeGh, env: dict[str, str]
) -> None:
    target = remote.push({"a.txt": "a\n"}, "second")
    gh.set(_runs(target, "success"))
    (remote.checkout / "tsw" / "ledger.py").write_text("local\n", encoding="utf-8")
    with pytest.raises(TswError) as dirty:
        su.pull(remote.checkout, env)
    assert dirty.value.details["reason"] == "checkout_dirty"
    assert "--no-pull" in dirty.value.message
    _git(remote.checkout, "checkout", "-q", "--", ".")
    _git(remote.checkout, "checkout", "-q", "-b", "topic")
    with pytest.raises(TswError) as branch:
        su.pull(remote.checkout, env)
    assert branch.value.details["reason"] == "not_on_main"
    _git(remote.checkout, "checkout", "-q", "main")
    _commit(remote.checkout, {"b.txt": "local\n"}, "local only")
    with pytest.raises(TswError) as diverged:
        su.pull(remote.checkout, env)
    assert diverged.value.details["reason"] == "not_fast_forward"
    assert not [c for c in gh.calls() if c["args"][:2] == ["run", "list"]]


@pytest.mark.use_case(UC)
def test_an_up_to_date_checkout_is_not_pulled_and_before_merge_can_stop_a_pull(
    remote: Remote, gh: FakeGh, env: dict[str, str]
) -> None:
    assert su.pull(remote.checkout, env) == {
        "pulled": False,
        "from": remote.first,
        "to": remote.first,
    }
    assert gh.calls() == []
    target = remote.push({"a.txt": "a\n"}, "second")
    gh.set(_runs(target, "success"))

    def decline(commit: str) -> None:
        raise su.rejected("没有确认", reason="not_confirmed", commit=commit)

    with pytest.raises(TswError):
        su.pull(remote.checkout, env, before_merge=decline)
    assert remote.head() == remote.first


@pytest.mark.use_case(UC)
def test_remote_slugs() -> None:
    assert su.remote_slug("https://github.com/acme/x.git") == ("github.com", "acme", "x")
    assert su.remote_slug("github.com:acme/x.git") == ("github.com", "acme", "x")  # scp-like
    assert su.remote_slug("ssh://ghe.example:22/acme/x") == ("ghe.example", "acme", "x")
    assert su.remote_slug("C:/repos/x") is None


# ---------------------------------------------------------------------- the update


@pytest.fixture
def h(home: Home) -> Harness:
    return Harness(home)


@pytest.fixture
def product(tmp_path: Path) -> tuple[Path, str, str]:
    """A product repository rendered at ``old``; ``new`` changes a skill and runtime code."""
    repo = tmp_path / "product"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    old = _commit(repo, {"tsw/ledger.py": "x = 1\n", "docs/a.md": "a\n"}, "first")
    new = _commit(
        repo,
        {"tsw/ledger.py": "x = 2\n", "tsw/host/orchestrate_skill.md": "skill\n"},
        "T901 change",
    )
    return repo, old, new


class Answers:
    """The user at the terminal: each prompt is recorded and answered in turn."""

    def __init__(self, *answers: bool | None) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, prompt: str, default: bool) -> bool | None:
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else default


def _settings(rules: list[str]) -> Path:
    path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json"
    data = {"env": {"KEEP": "1"}, "autoMode": {"allow": rules}, "theme": "dark"}
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _events(home: Home, kind: str = "host_update") -> list[dict[str, Any]]:
    return [
        {"data": e.data, "actor": e.actor}
        for e in FsStorage(home).read()
        if e.type == su.EVENT and e.data.get("kind") == kind
    ]


def _run(h: Harness, repo: Path, ask: Answers, **options: Any) -> dict[str, Any]:
    return su.run(
        h.home,
        h.ledger,
        env=dict(os.environ),
        options=su.Options(**options),
        ask=ask,
        repo=repo,
    )


@pytest.mark.use_case(UC)
def test_the_update_renders_updates_the_rules_records_and_lists_what_is_left(
    h: Harness, product: tuple[Path, str, str]
) -> None:
    repo, old, new = product
    record_render(h.home, {"commit": old, "dirty": False, "at": "t"})
    settings = _settings(["TaskSteward Worker Merge: old text", "Mine: keep me"])
    ask = Answers(True)
    out = _run(h, repo, ask)
    # One question: the rules (no rebuild); nothing else asked.
    assert len(ask.prompts) == 1 and "TaskSteward Worker Merge" in ask.prompts[0]
    assert out["actions"] == ["render", "host_rules"]
    assert read_marker(h.home.root)["rendered"]["commit"] == new
    # Only TaskSteward's rules changed, after a backup; the rest of the settings untouched.
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert data["env"] == {"KEEP": "1"} and data["theme"] == "dark"
    assert up.missing_rules(data["autoMode"]["allow"], AUTO_MODE_RULES) == []
    assert "Mine: keep me" in data["autoMode"]["allow"]
    backup = Path(out["results"]["host_rules"]["backup"])
    assert json.loads(backup.read_text(encoding="utf-8"))["autoMode"]["allow"][0].endswith(
        "old text"
    )
    # Runtime code changed: the app restarts; the skill is reread; then the main session.
    assert out["pending"] == ["reload"] and out["verified"] is False
    steps = out["user_steps"]
    assert any("重新打开 Claude app" in s for s in steps)
    assert any("orchestrate" in s for s in steps)
    assert steps[-1] == su.TELL_MAIN_SESSION
    # The ledger record and the marker the main session continues from.
    [event] = _events(h.home)
    assert event["actor"]["channel"] == "user-cli" and event["actor"]["role"] == "user"
    assert event["data"]["via"] == "terminal" and event["data"]["to"] == new
    assert event["data"]["actions"] == ["render", "host_rules"]
    with h.ledger.view() as conn:
        plan = up.build(
            h.home, env=os.environ, config=h.config.values, conn=conn, repo=repo, running=[new]
        )
    assert plan["state"]["last_update"]["sequence"] == out["sequence"]
    assert plan["state"]["last_update"]["to"] == new
    assert plan["pending"] == []  # the main session's verification after the restart


@pytest.mark.use_case(UC)
def test_rules_are_left_alone_when_declined_non_interactive_or_no_rules(
    h: Harness, product: tuple[Path, str, str]
) -> None:
    repo, _, new = product
    record_render(h.home, {"commit": new, "dirty": False, "at": "t"})
    settings = _settings(["TaskSteward Worker Merge: old text"])
    before = settings.read_text(encoding="utf-8")
    declined = _run(h, repo, Answers(False))
    assert "host_rules" not in declined["actions"]
    assert any("auto 模式规则" in s for s in declined["user_steps"])
    unattended = _run(h, repo, Answers(None))
    assert any("--yes" in s for s in unattended["user_steps"])
    ask = Answers()
    skipped = _run(h, repo, ask, rules=False)
    assert ask.prompts == [] and any("--no-rules" in s for s in skipped["user_steps"])
    assert settings.read_text(encoding="utf-8") == before
    assert "host_rules" in skipped["pending"] and skipped.get("ok") is False
    # --yes answers for an unattended run.
    approved = _run(h, repo, Answers(None), yes=True)
    assert approved["actions"] == ["host_rules"] and approved["pending"] == []


@pytest.mark.use_case(UC)
def test_a_rebuild_is_confirmed_as_a_restart_before_anything_changes(
    h: Harness, product: tuple[Path, str, str]
) -> None:
    repo, _, new = product
    record_render(h.home, {"commit": new, "dirty": False, "at": "t"})
    _settings(list(AUTO_MODE_RULES))
    with h.ledger.view() as conn:
        conn.execute("UPDATE meta SET value = '999' WHERE key = 'reducer_version'")
        conn.commit()
    for answer in (False, None):
        with pytest.raises(TswError) as stopped:
            _run(h, repo, Answers(answer))
        assert stopped.value.details["reason"] == "not_confirmed"
    assert "updated" not in read_marker(h.home.root)
    ask = Answers(True)
    out = _run(h, repo, ask)
    assert len(ask.prompts) == 1 and "重启 Claude app" in ask.prompts[0]
    assert out["actions"] == ["ledger_rebuild"]
    assert out["results"]["ledger_rebuild"]["projected_seq"] >= 1
    with h.ledger.view() as conn:  # readable again
        conn.execute("SELECT 1 FROM tasks").fetchall()
    assert _events(h.home)[-1]["data"]["actions"] == ["ledger_rebuild"]
    # Nothing in the commits asks for a reload, but a rebuild always ends with the app (r1 F3).
    assert out["user_steps"] == [su.REBUILT_STEP, su.TELL_MAIN_SESSION]
    # The pulled version is told the restart was confirmed: no second question.
    with h.ledger.view() as conn:
        conn.execute("UPDATE meta SET value = '999' WHERE key = 'reducer_version'")
        conn.commit()
    again = Answers()
    assert _run(h, repo, again, restart_confirmed=True)["actions"] == ["ledger_rebuild"]
    assert again.prompts == []


@pytest.mark.use_case(UC)
def test_an_installed_dashboard_is_restarted(h: Harness, product: tuple[Path, str, str]) -> None:
    repo, _, new = product
    record_render(h.home, {"commit": new, "dirty": False, "at": "t"})
    _settings(list(AUTO_MODE_RULES))
    env = dict(os.environ)
    ds.install(h.home, env, int(h.config.get("dashboard.port")))
    fake = Path(env[ds.STATE_ENV]) / "fake-schtasks.json"
    before = len(json.loads(fake.read_text("utf-8"))["calls"])
    out = _run(h, repo, Answers())
    assert out["actions"] == ["dashboard_restart"]
    calls = [c[0] for c in json.loads(fake.read_text("utf-8"))["calls"][before:]]
    assert calls.index("/End") < calls.index("/Run")  # the status queries come around them


@pytest.mark.use_case(UC)
def test_a_never_rendered_data_directory_is_rendered_at_the_checkout(
    h: Harness, product: tuple[Path, str, str]
) -> None:
    repo, _, new = product
    _settings(list(AUTO_MODE_RULES))
    out = _run(h, repo, Answers())
    assert out["from"] == out["to"] == new and out["actions"] == ["render"]
    assert out["pending"] == [] and out["verified"] is True


@pytest.mark.use_case(UC)
def test_a_local_build_is_rendered_from_the_work_tree_and_again_once_clean(
    h: Harness, product: tuple[Path, str, str]
) -> None:
    """--no-pull on uncommitted changes (r1 F2): rendered although the commit is the same."""
    repo, _, new = product
    record_render(h.home, {"commit": new, "dirty": False, "at": "t"})
    _settings(list(AUTO_MODE_RULES))
    (repo / "tsw" / "host" / "orchestrate_skill.md").write_text("local\n", encoding="utf-8")
    out = _run(h, repo, Answers())
    assert "未提交的改动" in out["notes"] and out["actions"] == ["render"]
    rendered = read_marker(h.home.root)["rendered"]
    assert (rendered["commit"], rendered["dirty"]) == (new, True)
    _git(repo, "checkout", "-q", "--", ".")
    # An untracked file is no local build (T367 live run: a stray NUL file).
    (repo / "untracked.txt").write_text("not a change\n", encoding="utf-8")
    again = _run(h, repo, Answers())  # the dirty record is replaced by a clean render
    assert "notes" not in again
    assert again["actions"] == ["render"]
    assert read_marker(h.home.root)["rendered"]["dirty"] is False
    assert _run(h, repo, Answers())["actions"] == []


@pytest.mark.use_case(UC)
def test_missing_settings_get_the_rules_and_unreadable_ones_are_left_to_the_user(
    h: Harness, product: tuple[Path, str, str]
) -> None:
    """r1 F5: no settings.json means every rule is missing; a broken one is not verified."""
    repo, _, new = product
    record_render(h.home, {"commit": new, "dirty": False, "at": "t"})
    settings = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json"
    assert not settings.exists()
    out = _run(h, repo, Answers(None), yes=True)
    assert out["actions"] == ["host_rules"] and out["verified"] is True
    allow = json.loads(settings.read_text(encoding="utf-8"))["autoMode"]["allow"]
    assert up.missing_rules(allow, AUTO_MODE_RULES) == []
    settings.write_text("{not json", encoding="utf-8")
    ask = Answers()
    broken = _run(h, repo, ask, yes=True)
    assert ask.prompts == [] and broken["actions"] == []
    assert broken["pending"] == ["host_rules"] and broken["verified"] is False
    assert any("不是合法的 JSON" in s for s in broken["user_steps"])
    assert settings.read_text(encoding="utf-8") == "{not json"


def _install_record(completed_at: str = "2026-01-01T00:00:00Z") -> None:
    """An ``install.json`` saying ``tsw setup`` installed this machine and keeps the user
    settings (no saved answers: rerunning the install fails)."""
    path = Path(os.environ["TSW_STATE_DIR"]) / "install.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {"version": 1, "status": "installed", "completed_at": completed_at}
    record["steps"] = {"user_settings": {"state": "done", "rules": []}}
    path.write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.use_case(UC)
def test_no_rules_holds_on_a_setup_machine_and_a_failed_reinstall_is_retried(
    h: Harness, product: tuple[Path, str, str]
) -> None:
    """r1 F1: --no-rules keeps the install script away too; r1 F4: a reinstall that failed is
    not verified and stays pending although the render moved on."""
    repo, _, new = product
    record_render(h.home, {"commit": new, "dirty": False, "at": "t"})
    settings = _settings(["TaskSteward Worker Merge: old text"])
    before = settings.read_text(encoding="utf-8")
    _install_record()
    skipped = _run(h, repo, Answers(), rules=False)
    assert skipped["actions"] == [] and "failed" not in skipped
    assert any("--no-rules" in s for s in skipped["user_steps"])
    assert settings.read_text(encoding="utf-8") == before
    # With the rules: the install script reruns (it keeps them here) but has no saved answers.
    failed = _run(h, repo, Answers())
    assert failed["failed"] == ["reinstall"] and failed["verified"] is False
    assert any("tsw setup install --interactive" in s for s in failed["user_steps"])
    assert read_marker(h.home.root)["updated"]["failed"] == ["reinstall"]

    def pending() -> list[str]:
        with h.ledger.view() as conn:
            plan = up.build(
                h.home, env=os.environ, config=h.config.values, conn=conn, repo=repo, running=[new]
            )
        return list(plan["pending"])

    # Nothing in the commits shows it any more; the record does, until an install completes.
    assert "reinstall" in pending()
    _install_record(completed_at="2999-01-01T00:00:00Z")
    assert "reinstall" not in pending()


@pytest.mark.use_case(UC)
def test_the_plan_sends_the_main_session_to_the_terminal_only_when_needed() -> None:
    rebuild = [{"action": "ledger_rebuild", "pending": True}]
    restart = [{"action": "reload", "mode": "restart_host", "pending": True}]
    successor = [{"action": "reload", "mode": "new_session", "pending": True}]
    rules = [{"action": "host_rules", "who": "user", "pending": True}]
    installed_rules = [{"action": "host_rules", "who": "orchestrator", "pending": True}]
    assert up.terminal_advice(rebuild)["recommended"]
    assert up.terminal_advice(restart)["reasons"] == ["reload"]
    assert up.terminal_advice(rules)["reasons"] == ["host_rules"]
    assert not up.terminal_advice(successor)["recommended"]
    assert not up.terminal_advice(installed_rules)["recommended"]
    assert up.terminal_advice([])["command"] == "tsw host update"


@pytest.mark.use_case(UC)
def test_untracked_files_do_not_block_a_pull_and_tracked_changes_are_listed(
    remote: Remote, gh: FakeGh, env: dict[str, str]
) -> None:
    target = remote.push({"a.txt": "a\n"}, "second")
    gh.set(_runs(target, "success"))
    (remote.checkout / "tsw" / "__pycache__").mkdir()
    (remote.checkout / "tsw" / "__pycache__" / "x.pyc").write_bytes(b"x")
    (remote.checkout / "tsw" / "ledger.py").write_text("local\n", encoding="utf-8")
    with pytest.raises(TswError) as dirty:
        su.pull(remote.checkout, env)
    assert dirty.value.details["changes"] == [" M tsw/ledger.py"]
    _git(remote.checkout, "checkout", "-q", "--", ".")
    assert su.pull(remote.checkout, env)["pulled"] and remote.head() == target


@pytest.mark.use_case(UC)
def test_an_invalid_configuration_or_a_quiesced_data_directory_stops_the_update(
    h: Harness, product: tuple[Path, str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    """PR #98 review: nothing acts on a broken configuration; a refused ledger record is not
    reported as a verified update."""
    from tsw.cli import main as cli_main  # noqa: PLC0415

    repo, _, new = product
    record_render(h.home, {"commit": new, "dirty": False, "at": "t"})
    _settings(list(AUTO_MODE_RULES))
    config = h.home.path("config/task-steward.json")
    good = config.read_text(encoding="utf-8")
    config.write_text(json.dumps({"version": 1, "unknown_key": 1}), encoding="utf-8")
    code = cli_main(["--home", str(h.home.root), "host", "update", "--no-pull", "--json"])
    assert code != 0 and "config" in capsys.readouterr().err
    config.write_text(good, encoding="utf-8")
    FsStorage(h.home).quiesce()
    with pytest.raises(TswError):
        _run(h, repo, Answers())
    assert "updated" not in read_marker(h.home.root)
    FsStorage(h.home).resume_writes()


@pytest.mark.use_case(UC)
def test_an_unverified_update_keeps_its_session_steps_until_the_main_session_verifies(
    h: Harness, product: tuple[Path, str, str]
) -> None:
    """PR #98 review: a second run after the render moved on still lists the restart; once the
    main session's update_record verifies it, the next run plans from the render again."""
    from tests.machine_harness import MACHINE  # noqa: PLC0415
    from tsw.host.maintenance import Maintenance  # noqa: PLC0415

    repo, old, new = product
    record_render(h.home, {"commit": old, "dirty": False, "at": "t"})
    _settings(["TaskSteward Worker Merge: old text"])
    first = _run(h, repo, Answers(False))
    assert su.RESTART_STEP in first["user_steps"] and first["verified"] is False
    second = _run(h, repo, Answers(True))
    assert second["from"] == old and second["actions"] == ["host_rules"]
    assert su.RESTART_STEP in second["user_steps"]
    Maintenance(h.home, h.ledger, "orch-1", MACHINE).update_record(
        {"from": old, "to": new, "verified": True}
    )
    assert read_marker(h.home.root)["updated"]["verified"] is True
    third = _run(h, repo, Answers())
    assert third["from"] == new and su.RESTART_STEP not in third["user_steps"]


@pytest.mark.use_case(UC)
def test_sessions_known_to_run_the_target_need_no_restart(
    h: Harness, product: tuple[Path, str, str]
) -> None:
    repo, old, new = product
    record_render(h.home, {"commit": old, "dirty": False, "at": "t"})
    _settings(list(AUTO_MODE_RULES))
    out = _run(h, repo, Answers(), running=[new])
    assert out["actions"] == ["render"] and "reload" not in out["pending"]
    assert su.RESTART_STEP not in out["user_steps"]
    # The changed skill is still to be re-read: not verified until the main session says so (r5).
    assert any("orchestrate" in s for s in out["user_steps"]) and out["verified"] is False
    again = _run(h, repo, Answers(), running=[new])
    assert any("orchestrate" in s for s in again["user_steps"])


@pytest.mark.use_case(UC)
def test_a_file_system_error_is_a_failed_action_and_the_rest_still_runs(
    h: Harness, product: tuple[Path, str, str]
) -> None:
    repo, _, new = product
    record_render(h.home, {"commit": new, "dirty": False, "at": "t"})
    settings = _settings(["TaskSteward Worker Merge: old text"])
    state = Path(os.environ["TSW_STATE_DIR"])
    state.mkdir(parents=True, exist_ok=True)
    (state / "backups").write_text("not a folder", encoding="utf-8")  # the backup cannot go there
    out = _run(h, repo, Answers(True))
    assert out["failed"] == ["host_rules"] and out["verified"] is False and out["ok"] is False
    assert "TaskSteward Worker Merge: old text" in settings.read_text(encoding="utf-8")
    assert _events(h.home)[-1]["data"]["failed"] == ["host_rules"]


@pytest.mark.use_case(UC)
def test_unchecked_session_steps_and_the_earliest_start_survive_later_runs(
    h: Harness, product: tuple[Path, str, str]
) -> None:
    """Review r4: re-reading a skill keeps the update unverified (F8); a later pull of only docs
    keeps the earliest start and its restart (F9)."""
    repo, old, new = product
    record_render(h.home, {"commit": old, "dirty": False, "at": "t"})
    _settings(list(AUTO_MODE_RULES))
    first = _run(h, repo, Answers())
    assert first["verified"] is False and first["from"] == old
    docs = _commit(repo, {"docs/b.md": "b\n"}, "docs only")
    second = _run(h, repo, Answers(), pulled={"from": new, "ci": "success"})
    assert second["from"] == old and second["to"] == docs and second["pulled"]["from"] == new
    assert su.RESTART_STEP in second["user_steps"]
    assert any("orchestrate" in s for s in second["user_steps"])
    third = _run(h, repo, Answers())
    assert third["from"] == old and su.RESTART_STEP in third["user_steps"]


@pytest.mark.use_case(UC)
def test_a_codex_data_directory_plans_and_writes_no_claude_rules(
    home: Home, product: tuple[Path, str, str]
) -> None:
    """PR review thread 2: Codex has no Claude Code auto-mode rules to keep."""
    h = codex_harness(home)
    repo, _, new = product
    record_render(h.home, {"commit": new, "dirty": False, "at": "t"})
    settings = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json"
    assert not settings.exists()  # every Claude rule would be "missing"
    ask = Answers()
    out = _run(h, repo, ask, yes=True)
    assert ask.prompts == [] and "host_rules" not in out["actions"]
    assert "host_rules" not in out["pending"] and not settings.exists()
    with h.ledger.view() as conn:
        plan = up.build(
            h.home, env=os.environ, config=h.config.values, conn=conn, repo=repo, running=[new]
        )
    assert not [a for a in plan["actions"] if a["action"] == "host_rules"]
    assert plan["state"]["host_rules"] == [] and plan["state"]["plugin"]["host"] == "codex"


@pytest.mark.use_case(UC)
def test_a_failed_codex_plugin_refresh_stays_pending_until_it_succeeds(
    home: Home,
    product: tuple[Path, str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR review thread 5: the render record moved on, but the Codex plugin cache did not."""
    h = codex_harness(home)
    repo, _, new = product
    fake = FakeCodex(tmp_path / "fake-codex")
    for key, value in fake.env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PATH", fake.path(os.environ["PATH"]))
    host_render.render(h.home)
    codex = str(fake.bin / "codex.cmd")
    market = str(h.home.root / codex_host.MARKETPLACE_DIR)
    for args in (["marketplace", "add", market], ["add", codex_host.PLUGIN_ID]):
        subprocess.run([codex, "plugin", *args], check=True, capture_output=True)
    record_render(h.home, {"commit": new, "dirty": False, "at": "t"})
    cached = next((Path(os.environ["CODEX_HOME"]) / "plugins" / "cache").rglob(".mcp.json"))
    cached.write_text("{}", encoding="utf-8")  # an older copy

    def plan() -> dict[str, Any]:
        with h.ledger.view() as conn:
            return up.build(
                h.home, env=os.environ, config=h.config.values, conn=conn, repo=repo, running=[new]
            )

    assert "plugin_copy" in plan()["pending"]
    monkeypatch.setenv("FAKE_CODEX_PLUGIN_FAIL", "plugin add")
    failed = _run(h, repo, Answers(), yes=True)
    assert failed["results"]["render"]["plugin"]["update"]["returncode"] != 0
    assert "plugin_copy" in plan()["pending"]
    # The next run on the same commit renders and refreshes again.
    monkeypatch.delenv("FAKE_CODEX_PLUGIN_FAIL")
    done = _run(h, repo, Answers(), yes=True)
    assert done["results"]["render"]["plugin"]["update"]["returncode"] == 0
    assert "plugin_copy" not in plan()["pending"]
    calls = [json.loads(line)["argv"] for line in fake.log.read_text(encoding="utf-8").splitlines()]
    adds = [argv for argv in calls if argv[:2] == ["plugin", "add"]]
    assert len(adds) == 3  # the install, the failed refresh, the one that worked
