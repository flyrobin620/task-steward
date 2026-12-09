"""The workdeck plugin manifest of the Dashboard (DN018 §3, CC018 §2; T309).

workdeck mounts any local web app that describes itself in a manifest (workdeck DN005 §11,
decision 0030). The Dashboard's manifest depends on this installation (the interpreter, the
product checkout and the data directory), so tsw generates it rather than shipping a file; the
Dashboard serves it at :data:`WELL_KNOWN_PATH`, ``tsw dashboard workdeck-manifest`` prints it, and
``tsw setup`` hands it to ``workdeck plugin add``.

The manifest makes workdeck start its own Dashboard (``spawn``) and sign in with the one-time token
in the address it prints (``query-token``): a manifest never carries a credential, and the hosted
service's tokens exist only as digests (DN022 §1, "常驻服务"), so there is nothing to give it.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from tsw.errors import rejected
from tsw.host import workdeck_metrics
from tsw.host.delivery import SENDER
from tsw.host.session_labels import LABELS_PATH

WELL_KNOWN_PATH = "/.well-known/workdeck-plugin.json"
PROTOCOL = 1
DEFAULT_ID = "tsw"
NAME = "TaskSteward Dashboard"
DESCRIPTION = "TaskSteward 的任务看板：任务、attempt 与会话，验收、退回与取消"
LABELS_REFRESH_SECONDS = 10
# The data directory's folders the Dashboard serves at /<folder>/ (status_app's WORK_DIR and
# SERVED_DIRS), declared in the manifest's ``files`` (workdeck DN005 §11.5, T368).
FILE_FOLDERS = ("work", "runs", "legacy")
# TaskSteward's accent colour: the design documents' HTML views use it (tools/docs.py reads it from
# here), and the portal shows the Dashboard's messages in it (``senders``; the user agreed to it in
# T373, T378).
ACCENT = "#3b5bdb"
# What workdeck puts in the environment of a process it starts for a ``spawn`` plugin when it
# starts it again after it exits (workdeck DN005 §2, W1): only then may the Dashboard end itself
# to be started on the current code (DN032 T7, T382).
RESPAWN_ENV = "WORKDECK_PLUGIN_RESPAWN"
# workdeck's rule for a plugin id (workdeck DN005 §11.2): the mount name /plugins/<id>/.
ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


def console_python(executable: str = sys.executable) -> str:
    """An interpreter that writes to its standard output: ``pythonw.exe`` (the hosted service's)
    has none, and workdeck reads the address from that output, so its ``python.exe`` sibling."""
    path = Path(executable)
    if path.name.lower() == "pythonw.exe":
        sibling = path.with_name("python.exe")
        if sibling.is_file():
            return str(sibling)
    return str(path)


def check_id(plugin_id: str) -> str:
    if not ID_PATTERN.fullmatch(plugin_id):
        raise rejected(
            "workdeck 插件 id 只能是小写字母、数字与连字符（1–32 个字符，以字母或数字开头）",
            reason="invalid_plugin_id",
            id=plugin_id,
        )
    return plugin_id


def manifest(
    home_root: Path,
    *,
    python: str,
    checkout: Path,
    plugin_id: str = DEFAULT_ID,
) -> dict[str, Any]:
    """The manifest (workdeck plugin protocol 1) for the Dashboard of ``home_root``."""
    return {
        "workdeckPlugin": PROTOCOL,
        "id": check_id(plugin_id),
        "name": NAME,
        "description": DESCRIPTION,
        "spawn": {
            "command": console_python(python),
            "args": [
                "-X",
                "utf8",
                "-m",
                "tsw",
                "status",
                "serve",
                "--no-open",
                "--home",
                str(home_root.resolve()),
            ],
            "cwd": str(checkout.resolve()),
        },
        "auth": {"type": "query-token"},
        "labels": {"path": LABELS_PATH, "refreshSeconds": LABELS_REFRESH_SECONDS},
        # The folders the Dashboard serves files of (work/ only registered outputs), so the portal
        # turns links to them in session messages into links here (DN029, workdeck DN005
        # §11.5, T368).
        "files": [
            {"root": str(home_root.resolve() / folder), "path": f"/{folder}/"}
            for folder in FILE_FOLDERS
        ],
        # The name the Dashboard gives its answers when it delivers them to a session as the user's
        # (session_inbox.SENDER), so the portal shows them as the Dashboard's bubbles in its colour
        # (DN018 §3, workdeck DN005 §11.2, T378).
        "senders": [{"from": SENDER, "color": ACCENT}],
        # Counts of tasks, questions, follow-ups and workers for the portal's usage metrics: the
        # page and every family with its label values, nothing else is taken (DN018 §2a, workdeck
        # DN018 §3, T427).
        "metrics": workdeck_metrics.declaration(),
    }


def describe(value: dict[str, Any]) -> str:
    """What ``workdeck plugin list`` shows for a spawned plugin (workdeck's ``describeUpstream``):
    ``starts: <command> <args…> (in <cwd>)``. It tells our entry from another one there."""
    spawn = value["spawn"]
    started = " ".join([spawn["command"], *spawn.get("args", [])])
    return f"starts: {started}" + (f" (in {spawn['cwd']})" if spawn.get("cwd") else "")


def to_json(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def digest(value: dict[str, Any]) -> str:
    """A stable digest of a manifest: what ``tsw setup`` records to tell whether it changed."""
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
