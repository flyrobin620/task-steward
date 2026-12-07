"""The release notes and the new-version check as separate processes (T400, DN030 §3, CC030 §3).

The full path runs a product checkout copied from this repository: its MCP server, started by the
plugin launcher for the main session, starts the check in the background when ``attention`` is
called, the check runs ``tsw host update-check`` as a child process against the copy's ``origin``
(a local bare repository), and a later ``attention`` tells the new version once. ``gh`` is the
stand-in ``tests/fixtures/fake_gh.py`` (simulated CI conclusions); git, the processes, the data
directory and its cache are real.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.component.test_terminal_update import FakeGh
from tests.setup_harness import git, make_product
from tests.support import child_env, run_json, run_tsw, slack
from tests.surface.hosts.claude_code.test_host_surface import INIT, call, mcp, payload
from tests.surface.test_self_update_surface import bound_worker_home
from tsw.home import open_home, record_render
from tsw.host import release_notes as rn
from tsw.host import update_notice as un

UC = "UC-HOST-014"
SLUG = "https://github.com/acme/task-steward.git"
# The available version's note goes above the ones this checkout has, whatever they are now.
AHEAD = rn.newest(rn.at(None)) + 1


def _available() -> dict[str, Any]:
    return {
        "outcome": "available",
        "checked_at": "2026-12-05T00:00:00Z",
        "target": "b" * 40,
        "target_date": "2026-12-06",
        "notes": [
            {"n": AHEAD, "date": "2026-12-06", "kind": "fix", "zh": "修好了", "en": "Fixed it"}
        ],
        "how": "ask_update",
    }


@pytest.mark.use_case(UC)
def test_release_notes_are_listed_in_any_session(tmp_path: Path) -> None:
    root, workdir = bound_worker_home(tmp_path)
    code, out = run_json("host", "release-notes")
    assert code == 0, out
    numbers = [n["n"] for n in out["notes"]]
    assert numbers and numbers == sorted(numbers, reverse=True)
    proc = run_tsw("host", "release-notes")
    assert proc.returncode == 0 and proc.stdout.startswith("[")
    # Read-only: a worker may run it, and the check too (refused only for writes).
    proc = run_tsw(
        "host",
        "release-notes",
        "--json",
        env=child_env(CLAUDE_CODE_HOST_SESSION_ID="w-1"),
        cwd=workdir,
    )
    assert proc.returncode == 0, proc.stderr
    assert root.is_dir()


@pytest.mark.use_case(UC)
def test_attention_tells_an_available_version_once(tmp_path: Path) -> None:
    root, _ = bound_worker_home(tmp_path)
    # TSW_UPDATE_CHECK=off (the tests' switch): no check starts; what was found is still told.
    state = root / "cache" / "update-check.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(_available()), encoding="utf-8")
    assert run_json("lease", "release", "--session", "orch-1", "--machine", "m1")[0] == 0
    replies = mcp(
        root,
        root,
        "orch-2",
        INIT,
        call(2, "lease_acquire"),
        call(3, "attention"),
        call(4, "attention"),
    )
    first, second = payload(replies[2]), payload(replies[3])
    assert first["update"]["notes"][0]["text"] == "修好了"
    assert first["update"]["how"] == "ask_update" and "更新 tsw" in first["update"]["message"]
    assert "update" not in second and "judgments" in second
    assert json.loads(state.read_text(encoding="utf-8"))["told_n"] == AHEAD


@pytest.mark.use_case(UC)
def test_a_session_without_the_lease_is_not_told(tmp_path: Path) -> None:
    root, _ = bound_worker_home(tmp_path)
    state = root / "cache" / "update-check.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(_available()), encoding="utf-8")
    # orch-1 holds the lease for another machine; this session reads only.
    replies = mcp(root, root, "orch-9", INIT, call(2, "attention"))
    assert "update" not in payload(replies[1])
    assert "told_n" not in json.loads(state.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------- the full path


class Product:
    """A product checkout copied from this repository, with an ``origin`` one commit ahead that
    brings release note ``n + 1``."""

    def __init__(self, tmp_path: Path) -> None:
        self.checkout = make_product(tmp_path)
        self.bare = tmp_path / "origin.git"
        subprocess.run(
            ["git", "clone", "-q", "--bare", str(self.checkout), str(self.bare)], check=True
        )
        git(self.checkout, "remote", "add", "origin", SLUG)
        git(self.checkout, "config", f"url.{self.bare.as_posix()}.insteadOf", SLUG)
        git(self.checkout, "fetch", "-q", "origin")
        self.installed = git(self.checkout, "rev-parse", "HEAD").strip()
        upstream = tmp_path / "upstream"
        subprocess.run(["git", "clone", "-q", str(self.bare), str(upstream)], check=True)
        notes = json.loads((upstream / rn.PATH).read_text(encoding="utf-8"))
        self.new = len(notes["notes"]) + 1
        notes["notes"].append(
            {
                "n": self.new,
                "date": "2099-01-01",
                "kind": "feature",
                "zh": "一个新功能",
                "en": "A new feature",
            }
        )
        (upstream / rn.PATH).write_text(json.dumps(notes, ensure_ascii=False), encoding="utf-8")
        for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
            git(upstream, "config", key, value)
        git(upstream, "commit", "-q", "-am", "notes")
        git(upstream, "push", "-q", "origin", "HEAD:main")
        self.target = git(upstream, "rev-parse", "HEAD").strip()


class Server:
    """The copy's MCP server for one session, one request at a time."""

    def __init__(self, product: Path, root: Path, session: str, env: dict[str, str]) -> None:
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-X",
                "utf8",
                str(product / "plugin" / "bin" / "tsw_launch.py"),
                "mcp",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env={**env, "CLAUDE_CODE_HOST_SESSION_ID": session},
            cwd=str(root),
        )

    def ask(self, message: dict[str, Any]) -> dict[str, Any]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def close(self) -> None:
        self.proc.communicate(timeout=slack(60))  # closes stdin, drains and closes the pipes


@pytest.mark.use_case(UC)
def test_the_main_session_checks_in_the_background_and_tells_once(tmp_path: Path) -> None:
    product = Product(tmp_path)
    env = child_env()
    env.pop("PYTHONPATH", None)  # the copy's own tsw, as an installed checkout
    env.pop("TSW_UPDATE_CHECK", None)  # this test is the check
    gh = FakeGh(tmp_path, env)
    gh.set({product.target: [{"name": "CI", "status": "completed", "conclusion": "success"}]})
    code, out = run_json("init")
    assert code == 0, out
    root = Path(out["home"])
    record_render(open_home(root), {"commit": product.installed, "dirty": False, "at": "x"})
    server = Server(product.checkout, root, "orch-1", env)
    try:
        server.ask(INIT)
        assert payload(server.ask(call(2, "lease_acquire")))
        # The first attention starts the check; it may tell already if the check was quicker
        # than the read after it (PR #137): the notice comes once either way.
        first = payload(server.ask(call(3, "attention")))
        deadline = time.monotonic() + slack(120)
        found: dict[str, Any] = {}
        while time.monotonic() < deadline:
            found = un.load(open_home(root))  # rereads while the server replaces the file
            if found.get("outcome") or found.get("last_attempt"):
                break
            time.sleep(0.2)
        assert found.get("outcome") == "available", found
        assert found["target"] == product.target and found["attempted_at"]
        second = payload(server.ask(call(4, "attention")))
        notices = [r["update"] for r in (first, second) if "update" in r]
        assert len(notices) == 1, (first, second)
        told = notices[0]
        assert [(n["n"], n["new"]) for n in told["notes"]] == [(product.new, True)]
        assert told["how"] == "ask_update" and "一个新功能" in told["message"]
        assert "update" not in payload(server.ask(call(5, "attention")))
    finally:
        server.close()
    # The check ran the copy's command line with the main session's runtime as the start, and
    # read the CI of the target only; the checkout itself did not move.
    runs = [c for c in gh.calls() if c["args"][:2] == ["run", "list"]]
    assert [c["args"][c["args"].index("--commit") + 1] for c in runs] == [product.target]
    assert git(product.checkout, "rev-parse", "HEAD").strip() == product.installed


@pytest.mark.use_case(UC)
def test_update_check_reports_a_newer_version_from_the_command_line(tmp_path: Path) -> None:
    product = Product(tmp_path)
    env = child_env()
    env.pop("PYTHONPATH", None)
    gh = FakeGh(tmp_path, env)
    gh.set({product.target: [{"name": "CI", "status": "completed", "conclusion": "success"}]})
    code, out = run_json("init")
    assert code == 0, out
    root = Path(out["home"])
    record_render(open_home(root), {"commit": product.installed, "dirty": False, "at": "x"})
    launcher = product.checkout / "plugin" / "bin" / "tsw_launch.py"
    words = [sys.executable, "-X", "utf8", str(launcher), "--home", str(root), "host"]
    proc = subprocess.run(
        [*words, "update-check", "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=slack(120),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    found = json.loads(proc.stdout.strip().splitlines()[-1])
    assert found["outcome"] == "available" and found["base"] == product.installed
    assert [n["n"] for n in found["notes"]] == [product.new]
    proc = subprocess.run(
        [*words, "update-check"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=slack(120),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "可以更新" in proc.stdout and "一个新功能" in proc.stdout
    assert "更新 tsw" in proc.stdout
    # Nothing was recorded: the main session's notice is untouched by a manual check.
    assert not (root / "cache" / "update-check.json").exists()
