"""A stand-in for the ``gh`` commands ``tsw host update`` runs (T367): ``auth status --json
hosts``, ``auth token`` and ``run list``.

``FAKE_GH_CONFIG`` names a JSON file: ``{"hosts": {<host>: [{"login", "active", "state"}]},
"tokens": {<login>: <token>}, "runs": {<commit>: [{"name", "status", "conclusion", "url"}]},
"fail": "<message>"}``. Each call is appended to ``FAKE_GH_LOG`` as JSON: the arguments and which
``GH_TOKEN`` the call carried (the stand-in's own fake tokens, never real ones).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any


def main(argv: list[str]) -> int:
    config: dict[str, Any] = json.loads(Path(os.environ["FAKE_GH_CONFIG"]).read_text("utf-8"))
    with Path(os.environ["FAKE_GH_LOG"]).open("a", encoding="utf-8") as log:
        log.write(json.dumps({"args": argv, "token": os.environ.get("GH_TOKEN")}) + "\n")
    if argv[:2] == ["auth", "status"]:
        host = argv[argv.index("--hostname") + 1]
        print(json.dumps({"hosts": {host: config.get("hosts", {}).get(host, [])}}))
        return 0
    if argv[:2] == ["auth", "token"]:
        user = argv[argv.index("--user") + 1]
        token = config.get("tokens", {}).get(user)
        if token is None:
            print(f"no oauth token found for {user}", file=sys.stderr)
            return 1
        print(token)
        return 0
    if argv[:2] == ["run", "list"]:
        if config.get("fail"):
            print(config["fail"], file=sys.stderr)
            return 1
        commit = argv[argv.index("--commit") + 1]
        print(json.dumps(config.get("runs", {}).get(commit, [])))
        return 0
    print(f"fake gh: unsupported {argv}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
