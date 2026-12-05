"""The Claude Code host's outputs before the host-neutral core (DN049 §4 item 1, T405).

:func:`collect` drives a fixed data directory through what the Claude host renders and what the
core tells its sessions: ``tsw host render``, the install hint and steps, ``attempt_start``
(prestart and dispatch), ``routine_start``, ``spare_start``, the MCP ``tools/list`` of every role
and the Dashboard's session links. ``tests/component/hosts/claude_code/test_claude_golden.py``
compares the result byte for byte with ``tests/fixtures/claude/golden/``, which was written from
``main`` before the core was changed and must not change while the core is reworked: a
difference means the Claude host's behavior changed.

Paths that differ between runs (the test's directory, the checkout, the interpreter) are replaced
by placeholders before comparing.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tests.machine_harness import MACHINE, Harness
from tsw import lease
from tsw.home import Home

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "claude" / "golden"
REPO = Path(__file__).resolve().parent.parent
# Set to rewrite the fixtures; only done once, from main before the change (DN049 §4 item 1).
WRITE_ENV = "TSW_GOLDEN_WRITE"
# Commits of the throwaway product checkout differ on every run.
_SHA = re.compile(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])")


def _variants(path: Path) -> list[str]:
    text = str(path)
    found = {text, text.replace("\\", "/"), json.dumps(text)[1:-1], text.replace("\\", "\\\\")}
    return sorted(found, key=len, reverse=True)


def normalizer(*places: tuple[Path, str]) -> Callable[[str], str]:
    """Replace each path (in every spelling a text may use) by its placeholder."""
    pairs: list[tuple[str, str]] = []
    for path, name in places:
        pairs.extend((variant, name) for variant in _variants(path))
    pairs.sort(key=lambda pair: len(pair[0]), reverse=True)

    def apply(text: str) -> str:
        for variant, name in pairs:
            text = text.replace(variant, name)
        return _SHA.sub("<SHA>", text)

    return apply


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def collect(home: Home, tmp: Path, monkeypatch: Any) -> dict[str, bytes]:
    """Every golden output, keyed by its file name under ``GOLDEN``."""
    from tsw.host import status  # noqa: PLC0415
    from tsw.host.identity import resolve  # noqa: PLC0415
    from tsw.host.mcp import Server  # noqa: PLC0415
    from tsw.hosts.claude_code.integration import install_hint, render_instructions  # noqa: PLC0415
    from tsw.setup.steps import manual_steps  # noqa: PLC0415

    monkeypatch.setattr(lease, "this_machine", lambda: MACHINE)
    norm = normalizer(
        (home.root, "<HOME>"), (tmp, "<TMP>"), (REPO, "<REPO>"), (Path(sys.executable), "<PY>")
    )
    out: dict[str, bytes] = {}

    h = Harness(
        home,
        {
            "control": {"language": "zh-CN"},
            "scheduling": {"spare": {"enabled": True, "count": 1, "max_age_hours": 1_000_000}},
        },
    )

    # tsw host render: every file it writes, and the list in its order.
    written = render_instructions(home)
    names = [p.relative_to(home.root).as_posix() for p in written]
    out["render/written.json"] = _json(names).encode("utf-8")
    for path, name in zip(written, names, strict=True):
        out[f"render/{name}"] = norm(path.read_bytes().decode("utf-8")).encode("utf-8")
    out["install-hint.txt"] = norm(install_hint(home)).encode("utf-8")
    out["manual-steps.txt"] = ("\n".join(manual_steps("<HOME>")) + "\n").encode("utf-8")

    # attempt_start, prestart then dispatch.
    h.register("T001")
    h.plan("T001")
    pre = h.run("attempt_start", task_id="T001", purpose="prestart", user_turn=True)
    out["attempt-start-prestart.json"] = norm(_json(pre)).encode("utf-8")
    h.register("T002")
    h.plan("T002")
    h.run("task_dispatch", task_id="T002", workdir="~/wt/T002", user_turn=True)
    started = h.run("attempt_start", task_id="T002", purpose="dispatch", user_turn=True)
    out["attempt-start-dispatch.json"] = norm(_json(started)).encode("utf-8")
    data = started["events"][0]["data"]
    h.run(
        "attempt_reconcile",
        task_id="T002",
        attempt=data["attempt"],
        generation=data["generation"],
        outcome="created",
        session_ref="w-T002",
        brief_delivered=True,
        receipt={"model": "claude-opus-5-5[1m]"},
    )

    # The routine session and a spare session.
    routine = h.run("routine_start", user_turn=True)
    out["routine-start.json"] = norm(_json(routine)).encode("utf-8")
    h.run("routine_bind", generation=routine["events"][0]["data"]["generation"], session_id="r-1")
    spare = h.run("spare_start", user_turn=True)
    out["spare-start.json"] = norm(_json(spare)).encode("utf-8")

    # The MCP tools/list of every role.
    places = {
        "orchestrator": ("orch-1", home.root),
        "worker": ("w-T002", home.root / "work" / "T002" / "a1"),
        "routine": ("r-1", home.root / "routine"),
        "none": ("stranger", tmp),
    }
    for role, (session, cwd) in places.items():
        env = {"CLAUDE_CODE_HOST_SESSION_ID": session}
        server = Server(home, env, cwd)
        with h.ledger.view() as conn:
            who = resolve(conn, home, env, cwd)
        assert who.role == role, (role, who.role)
        out[f"tools-{role}.json"] = norm(_json(server.tools(who))).encode("utf-8")

    # The Dashboard's session links.
    links = {
        "href": status.session_href(None, "local_abc"),
        "href-claude-app": status.session_href("claude-app", "local_abc"),
        "link": status.session_link(
            "T002", {"attempt": "a1", "session_ref": "local_abc", "session_name": "t002-a1-g1"}
        ),
    }
    out["session-links.json"] = _json(links).encode("utf-8")

    # tsw setup plan from a product checkout, with the Claude plugin commands' stand-in.
    from tests.setup_harness import (  # noqa: PLC0415
        fake_claude,
        make_product,
        run_setup,
        setup_env,
        write_answers,
    )

    setup = tmp / "setup"
    setup.mkdir()
    product, claude = make_product(setup), fake_claude(setup)
    answers = write_answers(setup, setup / "data")
    code, plan, text = run_setup(
        product, "plan", "--answers", str(answers), "--claude", str(claude), env=setup_env(setup)
    )
    assert code == 0, text
    plan_norm = normalizer(
        (product, "<PRODUCT>"),
        (setup, "<SETUP>"),
        (tmp, "<TMP>"),
        (Path(sys.executable), "<PY>"),
        (Path(sys.executable).parent, "<PYDIR>"),
    )
    out["setup-plan.json"] = plan_norm(_json({"code": code, "plan": plan})).encode("utf-8")
    return out


def compare(found: dict[str, bytes]) -> list[str]:
    """What differs from the committed fixtures (empty when identical)."""
    problems: list[str] = []
    expected = {
        p.relative_to(GOLDEN).as_posix(): p.read_bytes()
        for p in GOLDEN.rglob("*")
        if p.is_file() and p.name != "README.md"
    }
    for name in sorted(set(expected) | set(found)):
        if name not in found:
            problems.append(f"missing: {name}")
        elif name not in expected:
            problems.append(f"new: {name}")
        elif expected[name].replace(b"\r\n", b"\n") != found[name].replace(b"\r\n", b"\n"):
            problems.append(f"differs: {name}")
    return problems


def write(found: dict[str, bytes]) -> None:
    for name, data in found.items():
        target = GOLDEN / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
