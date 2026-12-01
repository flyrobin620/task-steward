"""Run one Codex turn to its end and note how it ended (CX006 §5.2).

``python codex_turn.py <done> <stdout> <stderr> -- <codex> exec resume <thread> … -``

tsw starts this script detached from itself, with nothing on its standard input: the prompt is
the file ``<stamp>.prompt`` next to ``<done>``, written whole before the script starts (T371
review r3 F11). The script runs the given ``codex`` command with that file as its input, its
output going to the two files, and when
``codex`` exits writes ``<done>``: the exit code and the time. The turn is Codex's own process and
runs to its end whatever becomes of the tsw process that started it. Standard library only, and
no ``tsw`` import: it runs as a file, wherever the package is.

Each delivery runs Codex at most once (T371 review r2 F8): before anything else the script claims
the delivery by creating ``<stamp>.claim`` next to ``<done>`` exclusively (its process id inside).
A runner that finds the claim taken, by another runner of the same delivery or by tsw having
given the delivery up (``void``), runs nothing: it adds its process id to ``<stamp>.lost`` and
exits with :data:`CLAIM_LOST`.

Fault injection (tests only): with ``codex_turn.slow_claim`` in ``TSW_TEST_FAULTS`` the script
waits ``TSW_TEST_CLAIM_DELAY`` seconds (default 5) before claiming.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

CLAIM_LOST = 3  # exit code of a runner that found the delivery claimed
FAULTS_ENV = "TSW_TEST_FAULTS"


def prompt_path(done: Path) -> Path:
    return done.with_suffix(".prompt")


def claim_path(done: Path) -> Path:
    return done.with_suffix(".claim")


def lost_path(done: Path) -> Path:
    return done.with_suffix(".lost")


def _slow_claim() -> None:
    faults = [f.strip().partition(":")[0] for f in (os.environ.get(FAULTS_ENV) or "").split(",")]
    if "codex_turn.slow_claim" in faults:
        time.sleep(float(os.environ.get("TSW_TEST_CLAIM_DELAY") or 5))


def claim(done: Path) -> bool:
    """Take the delivery for this runner; False when it was taken already."""
    try:
        fd = os.open(claim_path(done), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        with lost_path(done).open("a", encoding="utf-8") as lost:
            lost.write(f"{os.getpid()}\n")
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as held:
        held.write(f"{os.getpid()}\n")
    return True


def main(argv: list[str]) -> int:
    if len(argv) < 5 or argv[3] != "--":
        sys.stderr.write("usage: codex_turn.py <done> <stdout> <stderr> -- <command…>\n")
        return 2
    done, out, err, command = Path(argv[0]), Path(argv[1]), Path(argv[2]), argv[4:]
    _slow_claim()
    if not claim(done):
        return CLAIM_LOST
    started = time.time()
    try:
        with (
            prompt_path(done).open("rb") as stdin,
            out.open("ab") as stdout,
            err.open("ab") as stderr,
        ):
            # No console window: the hidden console this script runs in is enough (Windows).
            flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
            code = subprocess.call(
                command, stdin=stdin, stdout=stdout, stderr=stderr, creationflags=flags
            )
    except OSError as exc:
        code = -1
        with err.open("a", encoding="utf-8") as stderr:
            stderr.write(f"codex_turn: {exc}\n")
    record = {"returncode": code, "started": started, "ended": time.time()}
    tmp = done.with_name(done.name + ".tmp")
    tmp.write_text(json.dumps(record), encoding="utf-8")
    tmp.replace(done)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
