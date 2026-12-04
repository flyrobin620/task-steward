"""The Dashboard workdeck starts, and its plugin entry, follow a tsw update (DN032, T382).

workdeck starts its own Dashboard from the manifest's ``spawn`` (DN018 §3) and keeps a copy of
the manifest it was given. After an update both can be old: the process runs the code it loaded,
and the entry lacks what the manifest declares now. This module finds this data directory's entry
from what workdeck reports (``workdeck plugin list --json``, workdeck DN005 §11.4, W4), not from
the install record, so a machine that ``tsw setup`` did not install is covered too; compares it
with the manifest this checkout makes; asks the Dashboard that workdeck runs which commit it
runs (``/healthz``, T1); and brings both up to date with workdeck's own commands: ``plugin add
--replace`` when the entry differs (W3: only that plugin restarts) and ``plugin restart <id>``
when only the process is old (W2). A workdeck without those commands is reported, never worked
around by ending processes or restarting its daemon (T5).

workdeck is outside this repository: tests put ``tests/fixtures/fake_workdeck.py`` on ``PATH``.
The command line only uses this module (``update-plan``, ``dashboard restart``); the MCP server
never imports it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from tsw.home import Home
from tsw.host import dashboard_service, workdeck
from tsw.host.version import REPO_ROOT, head
from tsw.winproc import no_window

# What a workdeck daemon says it can do (workdeck DN005 §11.4, DN032 W1–W3).
RESTART = "plugin-restart"
RELOAD = "plugin-reload"
RESPAWN = "plugin-respawn"
# `workdeck plugin add` may restart an older daemon and wait for it (T309); restart waits 30 s.
TIMEOUT_SECONDS = 180
UPDATE_WORKDECK = (
    "本机的 workdeck 不支持只重启一个插件：请先在终端更新 workdeck（workdeck update），"
    "再运行 tsw dashboard restart（或在主会话中说一句，由主会话运行）"
)
# workdeck applies a changed entry in place unless its label endpoint changed, which restarts the
# whole daemon (workdeck DN005 §11.4): that is the user's to do (DN032 T5).
REWIRE = (
    "workdeck 中本数据目录的 Dashboard 条目的标签端点与当前 manifest 不同，替换它会重启 workdeck "
    "daemon（断开门户中的所有会话）：运行 tsw dashboard restart，它为每个这样的条目写出 manifest "
    "文件，并给出要在终端运行的 workdeck plugin add <文件> --replace"
)


def rewire_file(env: Mapping[str, str], home: Home, plugin_id: str) -> Path:
    """Where ``dashboard restart`` writes the manifest of an entry the user replaces by hand: the
    user's state folder (outside the data directory), per data directory and plugin id."""
    key = dashboard_service.home_key(home)
    return dashboard_service.state_dir(env) / "workdeck" / f"{plugin_id}-{key}.json"


def _write_rewire(env: Mapping[str, str], home: Home, value: Mapping[str, Any]) -> str:
    """Write the entry's manifest for the user and say what to run (self-review r2 F6): its own
    id, interpreter and this data directory, so another data directory's plugin is not touched."""
    path = rewire_file(env, home, str(value["id"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(workdeck.to_json(dict(value)), encoding="utf-8", newline="\n")
    return (
        f"插件 {value['id']} 的标签端点与当前 manifest 不同，替换它会重启 workdeck daemon"
        f'（断开门户中的所有会话）：确认后在终端运行 workdeck plugin add "{path}" --replace'
    )


def command(env: Mapping[str, str]) -> str | None:
    """The ``workdeck`` command on ``PATH`` (npm installs ``workdeck.cmd`` on Windows)."""
    return shutil.which("workdeck", path=env.get("PATH"))


def run(program: str, env: Mapping[str, str], *args: str) -> tuple[int, str, str]:
    """Run ``workdeck <args>`` without a shell: exit code, standard output, standard error."""
    try:
        proc = subprocess.run(
            [program, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=dict(env),
            timeout=TIMEOUT_SECONDS,
            creationflags=no_window(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)
    return proc.returncode, proc.stdout, proc.stderr


def same_path(a: str, b: Path) -> bool:
    """Whether ``a`` names the folder ``b`` (case and separators as the platform compares them)."""
    try:
        left = os.path.normcase(str(Path(a).resolve()))
    except (TypeError, ValueError, OSError):
        return False
    return left == os.path.normcase(str(b.resolve()))


def ours(entry: Mapping[str, Any], home_root: Path) -> bool:
    """Whether a workdeck entry starts this data directory's Dashboard: ``spawn`` runs
    ``-m tsw status serve … --home <this data directory>``, whatever its id."""
    spawn = entry.get("spawn")
    if not isinstance(spawn, dict):
        return False
    args: Any = cast("dict[str, Any]", spawn).get("args")
    if not isinstance(args, list):
        return False
    words = [a for a in cast("list[Any]", args) if isinstance(a, str)]
    if len(words) != len(cast("list[Any]", args)):
        return False
    serves = any(
        words[i : i + 4] == ["-m", "tsw", "status", "serve"] for i in range(len(words) - 3)
    )
    homes = [words[i + 1] for i, word in enumerate(words[:-1]) if word == "--home"]
    return serves and len(homes) == 1 and same_path(homes[0], home_root)


def wanted(entry: Mapping[str, Any], home_root: Path) -> dict[str, Any]:
    """The manifest this checkout makes for an entry: its own interpreter and id, the current
    product checkout and this data directory."""
    spawn = cast("dict[str, Any]", entry["spawn"])
    return workdeck.manifest(
        home_root,
        python=str(spawn["command"]),
        checkout=REPO_ROOT,
        plugin_id=str(entry["id"]),
    )


def _canonical(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def current(entry: Mapping[str, Any], manifest: Mapping[str, Any]) -> bool:
    """Whether workdeck's entry is the manifest: workdeck keeps the manifest without its
    protocol marker ``workdeckPlugin`` (workdeck ``parseManifest``) and every other field."""
    expected = {k: v for k, v in manifest.items() if k != "workdeckPlugin"}
    return _canonical(entry) == _canonical(expected)


def instance_health(upstream: Any, key: str) -> dict[str, Any] | None:
    """The ``/healthz`` of the Dashboard workdeck runs at ``upstream`` (a loopback origin) when
    it is this data directory's; None when it does not answer one (older than T1)."""
    if not isinstance(upstream, str):
        return None
    parts = urlsplit(upstream)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost") or not parts.port:
        return None
    answer = dashboard_service.health(parts.port)
    return answer if dashboard_service.ours(answer, key) else None


def _text_entries(program: str, env: Mapping[str, str], home_root: Path) -> list[str] | None:
    """Ids of this data directory's entries in an older workdeck's ``plugin list`` text (no
    ``--json``): ``<id>\\t<name>\\t<kind>\\tstarts: <command> <args…> (in <cwd>)``, the
    arguments joined with spaces and not quoted. The manifest puts ``--home <data directory>``
    last, so everything after the last ``--home`` is the folder, spaces included. None when the
    command fails."""
    code, out, _ = run(program, env, "plugin", "list")
    if code != 0:
        return None
    found: list[str] = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 4 or not parts[3].startswith("starts: "):
            continue
        started = parts[3][len("starts: ") :].rsplit(" (in ", 1)[0]
        at = started.rfind(" --home ")
        serves = " -m tsw status serve " in f" {started} "
        if serves and at >= 0 and same_path(started[at + len(" --home ") :], home_root):
            found.append(parts[0].strip())
    return found


def state(home: Home, env: Mapping[str, str]) -> dict[str, Any]:
    """What workdeck reports about this data directory's Dashboard (read-only, ``update-plan``).

    ``supported`` is whether workdeck answers ``plugin list --json``; ``entries`` lists this data
    directory's entries: ``current`` (the entry is the manifest made now; None when workdeck
    cannot tell), the daemon's ``state`` of the plugin and the ``commit`` its ``/healthz``
    reports (None when it runs code older than T1, or does not run).
    """
    program = command(env)
    if program is None:
        return {"command": False, "entries": []}
    key = dashboard_service.home_key(home)
    code, out, _ = run(program, env, "plugin", "list", "--json")
    data: Any = None
    if code == 0:
        try:
            data = json.loads(out)
        except ValueError:
            data = None
    if not isinstance(data, dict) or not isinstance(
        cast("dict[str, Any]", data).get("plugins"), list
    ):
        older = _text_entries(program, env, home.root)
        if older is None:
            # neither form answered: unknown, never "no entry" (self-review r1 F3)
            return {
                "command": True,
                "supported": False,
                "error": f"workdeck plugin list 失败（退出码 {code}）",
                "entries": [],
            }
        return {
            "command": True,
            "supported": False,
            "entries": [
                {"id": found, "current": None, "state": None, "commit": None} for found in older
            ],
        }
    listing = cast("dict[str, Any]", data)
    daemon = listing.get("daemon")
    daemon_info = cast("dict[str, Any]", daemon) if isinstance(daemon, dict) else {}
    raw_caps = daemon_info.get("capabilities")
    capabilities = sorted(
        str(c) for c in cast("list[Any]", raw_caps if isinstance(raw_caps, list) else [])
    )
    entries: list[dict[str, Any]] = []
    for item in cast("list[Any]", listing["plugins"]):
        if not isinstance(item, dict):
            continue
        entry = cast("dict[str, Any]", item).get("entry")
        if not isinstance(entry, dict) or not ours(cast("dict[str, Any]", entry), home.root):
            continue
        entry = cast("dict[str, Any]", entry)
        status = cast("dict[str, Any]", item).get("status")
        status = cast("dict[str, Any]", status) if isinstance(status, dict) else {}
        answer = instance_health(status.get("upstream"), key)
        want = wanted(entry, home.root)
        entries.append(
            {
                "id": entry.get("id"),
                "current": current(entry, want),
                # a changed label endpoint makes workdeck restart its daemon (self-review r1 F1)
                "rewire": _canonical({"l": entry.get("labels")})
                != _canonical({"l": want.get("labels")}),
                "state": status.get("state"),
                "error": status.get("error"),
                "started_at": status.get("startedAt"),
                "commit": answer.get("commit") if answer else None,
            }
        )
    return {
        "command": True,
        "supported": True,
        "running": daemon_info.get("running") is True,
        "capabilities": capabilities,
        "entries": entries,
    }


def behind(found: Mapping[str, Any], to: str | None) -> list[dict[str, Any]]:
    """The entries that do not follow the update to ``to``: the entry differs from the manifest,
    or the daemon runs the plugin on another commit. A daemon that does not run starts the
    plugin on the current code, so then only the entry counts. An older workdeck cannot say:
    its entries count only when the caller knows the Dashboard's code changed."""
    if found.get("error"):
        return [{"id": None, "why": "error"}]
    out: list[dict[str, Any]] = []
    for entry in cast("list[dict[str, Any]]", found.get("entries") or []):
        if not found.get("supported"):
            out.append({"id": entry.get("id"), "why": "unknown"})
        elif entry.get("current") is False:
            out.append({"id": entry.get("id"), "why": "entry", "rewire": bool(entry.get("rewire"))})
        elif found.get("running") and entry.get("commit") != to:
            out.append({"id": entry.get("id"), "why": "process"})
    return out


def user_step(found: Mapping[str, Any], late: list[dict[str, Any]]) -> str | None:
    """What the user does first when ``late`` cannot be brought up to date without restarting
    workdeck's daemon or without a newer workdeck (T5); None when tsw can do it."""
    if not late:
        return None
    if found.get("error"):
        return f"{found['error']}：请在终端运行 workdeck plugin list 查看原因"
    if not found.get("supported"):
        return UPDATE_WORKDECK
    caps = set(cast("list[str]", found.get("capabilities") or []))
    running = bool(found.get("running"))
    for item in late:
        if item["why"] == "entry" and running and item.get("rewire"):
            return REWIRE
        if item["why"] == "entry" and running and RELOAD not in caps:
            return UPDATE_WORKDECK
        if item["why"] == "process" and RESTART not in caps:
            return UPDATE_WORKDECK
    return None


def needs_user(found: Mapping[str, Any], late: list[dict[str, Any]]) -> bool:
    """Whether bringing ``late`` up to date is the user's step first (T5)."""
    return user_step(found, late) is not None


def _sync_record(env: Mapping[str, str], plugin_id: str, value: Mapping[str, Any]) -> None:
    """An entry ``tsw setup`` added and this command replaced: record the new digest, so the
    install's own check sees it current (DN032 T2)."""
    from tsw.setup.record import InstallRecord  # noqa: PLC0415  (command line only)

    record = InstallRecord.load(env)
    step = record.step("workdeck")
    if step.get("added") and str(step.get("id") or workdeck.DEFAULT_ID) == plugin_id:
        record.finish("workdeck", digest=workdeck.digest(dict(value)), failed_at=None)


def _tail(text: str, lines: int = 6) -> list[str]:
    return [line for line in text.splitlines() if line.strip()][-lines:]


def restart(home: Home, env: Mapping[str, str]) -> dict[str, Any]:
    """Bring the Dashboard workdeck runs up to date (``tsw dashboard restart``, T4): replace an
    entry that differs from the manifest, restart a process on an older commit, then wait until
    ``/healthz`` reports the product's ``HEAD``."""
    found = state(home, env)
    if not found.get("command"):
        return {"done": True, "skipped": "本机没有 workdeck 命令"}
    if found.get("error"):
        return {
            "done": False,
            "error": found["error"],
            "user_step": user_step(found, behind(found, None)),
        }
    entries = cast("list[dict[str, Any]]", found.get("entries") or [])
    if not entries:
        return {"done": True, "skipped": "workdeck 中没有本数据目录的 Dashboard 插件"}
    top = head()
    to = top.get("commit") if top else None
    if not found.get("supported"):
        return {
            "done": False,
            "entries": [{"id": e.get("id"), "result": "not_supported"} for e in entries],
            "user_step": UPDATE_WORKDECK,
        }
    program = cast("str", command(env))
    caps = set(cast("list[str]", found.get("capabilities") or []))
    running = bool(found.get("running"))
    results: list[dict[str, Any]] = []
    steps: list[str] = []
    for entry in entries:
        plugin_id = str(entry.get("id"))
        if entry.get("current") is False:
            if running and entry.get("rewire"):
                raw = _listed_entry(program, env, plugin_id)
                if raw is None:
                    results.append({"id": plugin_id, "result": "failed", "why": "entry"})
                    continue
                results.append({"id": plugin_id, "result": "not_supported", "why": "entry"})
                steps.append(_write_rewire(env, home, wanted(raw, home.root)))
                continue
            if running and RELOAD not in caps:
                results.append({"id": plugin_id, "result": "not_supported", "why": "entry"})
                steps.append(UPDATE_WORKDECK)
                continue
            raw = _listed_entry(program, env, plugin_id)
            if raw is None:
                results.append({"id": plugin_id, "result": "failed", "why": "entry"})
                continue
            value = wanted(raw, home.root)
            with tempfile.TemporaryDirectory(prefix="tsw-workdeck-") as folder:
                path = Path(folder) / "tsw-workdeck-plugin.json"
                path.write_text(workdeck.to_json(value), encoding="utf-8", newline="\n")
                code, out, err = run(program, env, "plugin", "add", str(path), "--replace")
            if code != 0:
                results.append(
                    {
                        "id": plugin_id,
                        "result": "failed",
                        "why": "entry",
                        "command": "workdeck plugin add <manifest> --replace",
                        "output": _tail(out + err),
                    }
                )
                continue
            _sync_record(env, plugin_id, value)
            results.append({"id": plugin_id, "result": "replaced", "output": _tail(out)})
        elif running and entry.get("commit") != to:
            if RESTART not in caps:
                results.append({"id": plugin_id, "result": "not_supported", "why": "process"})
                steps.append(UPDATE_WORKDECK)
                continue
            code, out, err = run(program, env, "plugin", "restart", plugin_id)
            results.append(
                {
                    "id": plugin_id,
                    "result": "restarted" if code == 0 else "failed",
                    "why": "process",
                    "output": _tail(out + err),
                }
            )
        else:
            results.append({"id": plugin_id, "result": "current"})
    ids = {str(e.get("id")) for e in entries}
    # wait for the entries this run handled; one left to the user would only run out the clock
    handled = {str(r["id"]) for r in results if r["result"] in ("replaced", "restarted", "current")}
    after = _wait(
        home, env, to, dashboard_service.wait_seconds(env), ids=handled, was_running=running
    )
    late = behind(after, to)
    # an entry this run replaced or restarted that still does not follow the update failed, even
    # beside another entry's user step (PR #116 review); so did a daemon that stopped meanwhile
    for r in results:
        if r["result"] in ("replaced", "restarted") and not _converged(
            after, to, {r["id"]}, running
        ):
            r["result"] = "failed"
            r["why"] = "not_current_after_wait"
    step = "；".join(dict.fromkeys(steps)) or None
    failed = any(r["result"] == "failed" for r in results)
    return {
        "done": _converged(after, to, ids, running) and not failed and step is None,
        "failed": failed,
        "head": to,
        "entries": results,
        "after": after.get("entries"),
        **({"error": after["error"]} if after.get("error") else {}),
        **({"late": late} if late else {}),
        **({"user_step": step} if step else {}),
    }


def _listed_entry(program: str, env: Mapping[str, str], plugin_id: str) -> dict[str, Any] | None:
    """The entry workdeck has under ``plugin_id`` (its interpreter is kept)."""
    code, out, _ = run(program, env, "plugin", "list", "--json")
    if code != 0:
        return None
    try:
        data: Any = json.loads(out)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    for item in cast("list[Any]", cast("dict[str, Any]", data).get("plugins") or []):
        if not isinstance(item, dict):
            continue
        entry: Any = cast("dict[str, Any]", item).get("entry")
        if isinstance(entry, dict) and cast("dict[str, Any]", entry).get("id") == plugin_id:
            return cast("dict[str, Any]", entry)
    return None


def _converged(found: Mapping[str, Any], to: str | None, ids: set[str], was_running: bool) -> bool:
    """workdeck answered, still lists every entry in ``ids``, and none is behind ``to`` (a
    failed or empty answer is not convergence, self-review r1 F3). When the daemon ran before,
    each of them must also answer ``/healthz`` with ``to``: a daemon that stopped meanwhile
    starts nothing to check (PR #116 review)."""
    if found.get("error") or not found.get("supported"):
        return False
    entries = cast("list[dict[str, Any]]", found.get("entries") or [])
    listed = {str(e.get("id")) for e in entries}
    # only the entries asked about (self-review r4 F8): another one may wait on the user
    if not ids <= listed or any(str(x["id"]) in ids for x in behind(found, to)):
        return False
    if was_running:
        return bool(found.get("running")) and all(
            e.get("commit") == to for e in entries if str(e.get("id")) in ids
        )
    return True


def _wait(
    home: Home,
    env: Mapping[str, str],
    to: str | None,
    seconds: float,
    *,
    ids: set[str],
    was_running: bool,
) -> dict[str, Any]:
    """workdeck's report once every entry follows ``to``, or the last one at the deadline."""
    deadline = time.monotonic() + seconds
    while True:
        found = state(home, env)
        if _converged(found, to, ids, was_running) or time.monotonic() >= deadline:
            return found
        time.sleep(0.5)


def restart_deck(home: Home, env: Mapping[str, str]) -> dict[str, Any]:
    """``dashboard_restart`` of the update on closing Claude app (DN033): only the
    Dashboard workdeck starts and its entry; the hosted service that runs the update restarts
    itself by ending afterwards (CC033)."""
    # The new code registers a task an older tsw registered again (CC033): the service that ends
    # after this update is then started by the repeating time trigger.
    reregistered = dashboard_service.reregister_if_stale(home, env)
    deck = restart(home, env)
    failed = bool(deck.get("failed")) or (deck.get("done") is False and not deck.get("user_step"))
    return {
        "hosted": "由 Dashboard 服务在更新结束后自己重启",
        **({"reregistered": True} if reregistered else {}),
        "workdeck": deck,
        **({"ok": False} if failed else {}),
    }


def restart_all(home: Home, env: Mapping[str, str], port: int) -> dict[str, Any]:
    """``tsw dashboard restart`` (DN032 T4): the hosted service as before (its fields stay
    at the top), then the Dashboard workdeck starts and its entry under ``workdeck``."""
    hosted = dashboard_service.restart(home, env, port)
    deck = restart(home, env)
    # a sync that failed fails the action, even beside another entry's user step: the terminal
    # update records it as failed, not done (self-review r1 F4, r2 F7); only waiting on the
    # user's step is not a failure
    failed = bool(deck.get("failed")) or (deck.get("done") is False and not deck.get("user_step"))
    return {**hosted, "workdeck": deck, **({"ok": False} if failed else {})}
