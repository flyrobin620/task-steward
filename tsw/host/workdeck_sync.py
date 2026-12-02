"""The Dashboard workdeck starts, and its plugin entry, follow a tsw update (DN006 §9.8.2, T382).

workdeck starts its own Dashboard from the manifest's ``spawn`` (DN006 §8.10) and keeps a copy of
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

# What a workdeck daemon says it can do (workdeck DN005 §11.4, DN006 §9.8.2 W1–W3).
RESTART = "plugin-restart"
RELOAD = "plugin-reload"
RESPAWN = "plugin-respawn"
# `workdeck plugin add` may restart an older daemon and wait for it (T309); restart waits 30 s.
TIMEOUT_SECONDS = 180
UPDATE_WORKDECK = (
    "本机的 workdeck 不支持只重启一个插件：请先在终端更新 workdeck（workdeck update），"
    "再运行 tsw dashboard restart（或在主会话中说一句，由主会话运行）"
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


def _text_entries(program: str, env: Mapping[str, str], home_root: Path) -> list[str]:
    """Ids of this data directory's entries in an older workdeck's ``plugin list`` text (no
    ``--json``): ``<id>\\t<name>\\t<kind>\\tstarts: <command> <args…> (in <cwd>)``."""
    code, out, _ = run(program, env, "plugin", "list")
    if code != 0:
        return []
    found: list[str] = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 4 or not parts[3].startswith("starts: "):
            continue
        started = parts[3][len("starts: ") :].split(" (in ")[0].split(" ")
        if ours({"spawn": {"args": started}}, home_root):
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
        return {
            "command": True,
            "supported": False,
            "entries": [
                {"id": found, "current": None, "state": None, "commit": None}
                for found in _text_entries(program, env, home.root)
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
        entries.append(
            {
                "id": entry.get("id"),
                "current": current(entry, wanted(entry, home.root)),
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
    out: list[dict[str, Any]] = []
    for entry in cast("list[dict[str, Any]]", found.get("entries") or []):
        if not found.get("supported"):
            out.append({"id": entry.get("id"), "why": "unknown"})
        elif entry.get("current") is False:
            out.append({"id": entry.get("id"), "why": "entry"})
        elif found.get("running") and entry.get("commit") != to:
            out.append({"id": entry.get("id"), "why": "process"})
    return out


def needs_user(found: Mapping[str, Any], late: list[dict[str, Any]]) -> bool:
    """Whether bringing ``late`` up to date needs a newer workdeck first (T5)."""
    if not late:
        return False
    if not found.get("supported"):
        return True
    caps = set(cast("list[str]", found.get("capabilities") or []))
    for item in late:
        if item["why"] == "entry" and found.get("running") and RELOAD not in caps:
            return True
        if item["why"] == "process" and RESTART not in caps:
            return True
    return False


def _sync_record(env: Mapping[str, str], plugin_id: str, value: Mapping[str, Any]) -> None:
    """An entry ``tsw setup`` added and this command replaced: record the new digest, so the
    install's own check sees it current (DN006 §9.8.2 T2)."""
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
    user_step = None
    for entry in entries:
        plugin_id = str(entry.get("id"))
        if entry.get("current") is False:
            if running and RELOAD not in caps:
                results.append({"id": plugin_id, "result": "not_supported", "why": "entry"})
                user_step = UPDATE_WORKDECK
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
                user_step = UPDATE_WORKDECK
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
    after = _wait(home, env, to, dashboard_service.wait_seconds(env))
    late = behind(after, to)
    return {
        "done": not late and all(r["result"] != "failed" for r in results) and user_step is None,
        "head": to,
        "entries": results,
        "after": after.get("entries"),
        **({"user_step": user_step} if user_step else {}),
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


def _wait(home: Home, env: Mapping[str, str], to: str | None, seconds: float) -> dict[str, Any]:
    """workdeck's report once every entry follows ``to``, or the last one at the deadline."""
    deadline = time.monotonic() + seconds
    while True:
        found = state(home, env)
        if not behind(found, to) or time.monotonic() >= deadline:
            return found
        time.sleep(0.5)


def restart_all(home: Home, env: Mapping[str, str], port: int) -> dict[str, Any]:
    """``tsw dashboard restart`` (DN006 §9.8.2 T4): the hosted service as before (its fields stay
    at the top), then the Dashboard workdeck starts and its entry under ``workdeck``."""
    hosted = dashboard_service.restart(home, env, port)
    return {**hosted, "workdeck": restart(home, env)}
