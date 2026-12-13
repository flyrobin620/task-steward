"""A server that ignores the end of its input: records its PID, then sleeps."""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import time
from pathlib import Path


def write_pid(target: Path) -> None:
    """Write this process's PID via a sibling temp file and atomic replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp = Path(handle.name)
            handle.write(str(os.getpid()))
            handle.flush()
        tmp.replace(target)
    except BaseException:
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    write_pid(Path(sys.argv[1]))
    time.sleep(120)
