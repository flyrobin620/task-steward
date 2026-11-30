"""A stand-in for the ``codex`` command line that tsw's Codex session adapter runs (CX006 §5).

- ``codex app-server``: ``fake_codex_app_server.py`` (threads kept in ``FAKE_CODEX_STATE``);
- ``codex exec resume <thread> --json … -``: reads the prompt from standard input and, by
  ``FAKE_CODEX_EXEC``: ``ok`` (default) prints ``thread.started``, ``turn.started`` and
  ``turn.completed`` as ``--json`` does (measured M3) and records the prompt as the thread's
  first user message; ``writer`` fails as a thread the desktop app holds does ("already has an
  active writer"); ``reject`` exits with an error before any turn; ``hang`` never starts a turn;
  ``slow`` starts it after ``FAKE_CODEX_EXEC_SECONDS`` (default 3);
- ``codex queue --thread <thread> --message <text>``: succeeds, or fails with
  ``FAKE_CODEX_QUEUE=fail``, or answers only after a few seconds with ``FAKE_CODEX_QUEUE=hang``.

Every ``exec`` and ``queue`` call is appended to ``FAKE_CODEX_LOG`` as one JSON line
(``argv``, ``stdin`` and the sha256 of the bytes read from it).
"""

import hashlib
import json
import os
import runpy
import sys
import time
from pathlib import Path

APP_SERVER = Path(__file__).resolve().with_name("fake_codex_app_server.py")


def log(entry: dict) -> None:
    with Path(os.environ["FAKE_CODEX_LOG"]).open("a", encoding="utf-8") as out:
        out.write(json.dumps(entry) + "\n")


def first_message(thread: str, prompt: str) -> None:
    raw = os.environ.get("FAKE_CODEX_STATE")
    if not raw:
        return
    path = Path(raw)
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"threads": {}}
    found = data.setdefault("threads", {}).setdefault(thread, {"name": None, "cwd": None})
    if not found.get("preview"):
        found["preview"] = prompt
    path.write_text(json.dumps(data), encoding="utf-8")


def main(args: list[str]) -> int:
    if args[:1] == ["app-server"]:
        runpy.run_path(str(APP_SERVER), run_name="__main__")
        return 0
    if args[:2] == ["exec", "resume"]:
        thread = args[2]
        data = sys.stdin.buffer.read()
        prompt = data.decode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        log({"argv": args, "stdin": prompt, "stdin_sha256": digest, "cwd": str(Path.cwd())})
        mode = os.environ.get("FAKE_CODEX_EXEC", "ok")
        if mode == "writer":
            sys.stderr.write(f"Error: thread {thread} already has an active writer\n")
            return 1
        if mode == "reject":
            sys.stderr.write("Error: the model is not available\n")
            return 1
        if mode == "hang":
            time.sleep(120)
            return 0
        if mode == "slow":  # starts the turn, but only after a few seconds
            time.sleep(float(os.environ.get("FAKE_CODEX_EXEC_SECONDS") or 3))
        print(json.dumps({"type": "thread.started", "thread_id": thread}), flush=True)
        print(json.dumps({"type": "turn.started"}), flush=True)
        first_message(thread, prompt)
        print(json.dumps({"type": "turn.completed", "usage": {}}), flush=True)
        return 0
    if args[:1] == ["queue"]:
        log({"argv": args, "cwd": str(Path.cwd())})
        if os.environ.get("FAKE_CODEX_QUEUE") == "hang":  # answers after tsw's deadline
            time.sleep(float(os.environ.get("FAKE_CODEX_QUEUE_SECONDS") or 5))
            return 0
        if os.environ.get("FAKE_CODEX_QUEUE") == "fail":
            sys.stderr.write("Error: queue unavailable\n")
            return 1
        print("queued")
        return 0
    sys.stderr.write(f"fake codex: unsupported {args}\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
