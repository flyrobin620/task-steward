"""Run one Codex turn to its end and note how it ended (CX006 §5.2).

``python codex_turn.py <done> <stdout> <stderr> -- <codex> exec resume <thread> … -``

tsw starts this script detached from itself, with the prompt on its standard input; the script
runs the given ``codex`` command with that input, its output going to the two files, and when
``codex`` exits writes ``<done>``: the exit code and the time. The turn is Codex's own process and
runs to its end whatever becomes of the tsw process that started it. Standard library only, and
no ``tsw`` import: it runs as a file, wherever the package is.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) < 5 or argv[3] != "--":
        sys.stderr.write("usage: codex_turn.py <done> <stdout> <stderr> -- <command…>\n")
        return 2
    done, out, err, command = Path(argv[0]), Path(argv[1]), Path(argv[2]), argv[4:]
    started = time.time()
    try:
        with out.open("ab") as stdout, err.open("ab") as stderr:
            # No console window: this script runs detached, with none to share (Windows).
            flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
            code = subprocess.call(
                command, stdin=sys.stdin, stdout=stdout, stderr=stderr, creationflags=flags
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
