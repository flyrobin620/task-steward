"""A stand-in for ``github.exe`` (GitHub Copilot app 1.6+ CLI), for tests of Copilot Dashboard
delivery (CP012 §2.4).

Reads JSON state from ``FAKE_GITHUB_STATE``:
- ``sessions``: mapping ``session_id -> dict`` returned by ``session status --json -- <id>``;
  missing ids exit 1 with the app's own message.
- ``status_error`` / ``send_error``: optional ``{"rc": int, "stdout": str, "stderr": str}``.
- ``send_sleep`` / ``status_sleep``: optional delay in seconds (for timeout tests).
- ``send_stdout``: optional override for stdout on exit 0 (for missing-receipt tests).

Every ``session send`` call appends ``{"session": id, "message": text, "argv": argv}`` to
``FAKE_GITHUB_LOG`` (JSONL) when that environment variable is set.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any


def _state() -> dict[str, Any]:
    path = os.environ.get("FAKE_GITHUB_STATE")
    if not path or not Path(path).is_file():
        return {}
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _log(entry: dict[str, Any]) -> None:
    path = os.environ.get("FAKE_GITHUB_LOG")
    if not path:
        return
    with Path(path).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore[reportAttributeAccessIssue]
    sys.stderr.reconfigure(encoding="utf-8")  # pyright: ignore[reportAttributeAccessIssue]
    argv = sys.argv[1:]
    state = _state()
    if len(argv) >= 2 and argv[0] == "session" and argv[1] == "status":
        if state.get("status_sleep"):
            time.sleep(float(state["status_sleep"]))
        err = state.get("status_error")
        if err:
            sys.stdout.write(str(err.get("stdout", "")))
            sys.stderr.write(str(err.get("stderr", "")))
            return int(err.get("rc", 1))
        rest = argv[2:]
        if "--" in rest:
            idx = rest.index("--")
            opts, pos = rest[:idx], rest[idx + 1 :]
        else:
            opts, pos = (
                [a for a in rest if a.startswith("-")],
                [a for a in rest if not a.startswith("-")],
            )
        if "--json" not in opts or len(pos) != 1:
            sys.stderr.write(f"unexpected arguments: {argv}\n")
            return 2
        sid = pos[0]
        sessions: dict[str, Any] = state.get("sessions") or {}
        found = sessions.get(sid)
        if found is None:
            sys.stderr.write(
                f"No session or chat has the ID {sid}. Run `github session list` to see the IDs.\n"
            )
            return 1
        sys.stdout.write(json.dumps(found, ensure_ascii=False) + "\n")
        return 0
    if len(argv) >= 2 and argv[0] == "session" and argv[1] == "send":
        if state.get("send_sleep"):
            time.sleep(float(state["send_sleep"]))
        rest = argv[2:]
        if "--" in rest:
            idx = rest.index("--")
            pos = rest[idx + 1 :]
        else:
            pos = rest
        if len(pos) != 2:
            sys.stderr.write(f"unexpected arguments: {argv}\n")
            return 2
        sid, text = pos
        _log({"session": sid, "message": text, "argv": argv})
        err = state.get("send_error")
        if err:
            sys.stdout.write(str(err.get("stdout", "")))
            sys.stderr.write(str(err.get("stderr", "")))
            return int(err.get("rc", 1))
        if "send_stdout" in state:
            sys.stdout.write(str(state["send_stdout"]))
            return 0
        sessions = state.get("sessions") or {}
        if sid not in sessions:
            sys.stderr.write(
                f"No session or chat has the ID {sid}. Run `github session list` to see the IDs.\n"
            )
            return 1
        sys.stdout.write(f"Message sent to {sid}.\n")
        return 0
    sys.stderr.write(f"unrecognized subcommand: {' '.join(argv)}\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
