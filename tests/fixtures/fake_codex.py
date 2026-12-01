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

The install commands (CX006 §8; shapes as codex-cli 0.163.0 printed them in an isolated
``CODEX_HOME``), with their state in ``$CODEX_HOME/fake-plugins.json`` and the tables Codex
writes appended to (and removed from) ``$CODEX_HOME/config.toml``; each call is logged too:

- ``codex login status``: logged in (exit 0, an output that shows part of an API key), or not
  with ``FAKE_CODEX_LOGIN=out`` (exit 1);
- ``codex plugin marketplace add|list|remove``, ``codex plugin add|list|remove`` with ``--json``;
  ``marketplace add`` refuses a name added from another source, ``plugin add`` copies the plugin
  into ``$CODEX_HOME/plugins/cache/<marketplace>/<plugin>/<version>``;
- ``FAKE_CODEX_PLUGIN_FAIL`` names commands that fail (``plugin add``, ``marketplace remove`` …,
  comma separated).
"""

import hashlib
import json
import os
import runpy
import shutil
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


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def plugin_state() -> dict:
    path = codex_home() / "fake-plugins.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"marketplaces": {}, "installed": {}}


def save_plugins(data: dict) -> None:
    folder = codex_home()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "fake-plugins.json").write_text(json.dumps(data), encoding="utf-8")


def config_add(text: str) -> None:
    """Append a table the way Codex writes it: a blank line before it, ``\\n`` endings."""
    path = codex_home() / "config.toml"
    old = path.read_bytes().decode("utf-8") if path.is_file() else ""
    gap = "\n" if old and not old.endswith("\n\n") else ""
    path.write_bytes((old + gap + text).encode("utf-8"))


def config_drop(header: str) -> None:
    path = codex_home() / "config.toml"
    if not path.is_file():
        return
    lines = path.read_bytes().decode("utf-8").splitlines(keepends=True)
    kept, skipping = [], False
    for line in lines:
        if line.startswith("["):
            skipping = line.strip() == header
        if not skipping:
            kept.append(line)
    path.write_bytes("".join(kept).encode("utf-8"))


def failing(command: str) -> bool:
    return command in (os.environ.get("FAKE_CODEX_PLUGIN_FAIL") or "").split(",")


def fail(message: str) -> int:
    sys.stderr.write(f"Error: {message}\n")
    return 1


def marketplace(words: list[str], data: dict) -> int:
    if words[0] == "list":
        if failing("marketplace list"):
            return fail("marketplace list failed")
        listed = [{"name": n, "root": r} for n, r in data["marketplaces"].items()]
        print(json.dumps({"marketplaces": listed}, indent=2))
        return 0
    if failing(f"marketplace {words[0]}"):
        return fail(f"marketplace {words[0]} failed")
    if words[0] == "add":
        root = str(Path(words[1]).resolve())
        listing = Path(root) / ".agents" / "plugins" / "marketplace.json"
        name = json.loads(listing.read_text(encoding="utf-8"))["name"]
        known = data["marketplaces"].get(name)
        if known is not None and known != root:
            return fail(
                f"marketplace '{name}' is already added from a different source; "
                "remove it before adding this source"
            )
        if known is None:
            data["marketplaces"][name] = root
            save_plugins(data)
            config_add(f"[marketplaces.{name}]\nsource_type = \"local\"\nsource = '{root}'\n")
        added = {"marketplaceName": name, "installedRoot": root, "alreadyAdded": known is not None}
        print(json.dumps(added, indent=2))
        return 0
    name = words[1]
    if name not in data["marketplaces"]:
        return fail(f"marketplace `{name}` is not configured or installed")
    del data["marketplaces"][name]
    save_plugins(data)
    config_drop(f"[marketplaces.{name}]")
    print(json.dumps({"marketplaceName": name, "installedRoot": None}, indent=2))
    return 0


def plugin(args: list[str]) -> int:
    data = plugin_state()
    words = [a for a in args if not a.startswith("--")]
    if words[:1] == ["marketplace"]:
        return marketplace(words[1:], data)
    if words[:1] == ["list"]:
        if failing("plugin list"):
            return fail("plugin list failed")
        installed = [
            {
                "pluginId": pid,
                "installed": True,
                "enabled": True,
                "source": {"source": "local", "path": entry["path"]},
            }
            for pid, entry in data["installed"].items()
        ]
        print(json.dumps({"installed": installed, "available": []}, indent=2))
        return 0
    pid = words[1]
    name, market = pid.split("@")
    if failing(f"plugin {words[0]}"):
        return fail(f"plugin {words[0]} failed")
    if words[0] == "add":
        root = data["marketplaces"].get(market)
        if root is None:
            return fail(f"marketplace `{market}` is not configured")
        source = Path(root) / "plugins" / name
        manifest = source / ".codex-plugin" / "plugin.json"
        version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
        cache = codex_home() / "plugins" / "cache" / market / name / version
        if cache.exists():
            shutil.rmtree(cache)
        shutil.copytree(source, cache)
        if pid not in data["installed"]:
            config_add(f'[plugins."{pid}"]\nenabled = true\n')
        data["installed"][pid] = {"path": str(source)}
        save_plugins(data)
        print(json.dumps({"pluginId": pid, "version": version, "installedPath": str(cache)}))
        return 0
    data["installed"].pop(pid, None)
    save_plugins(data)
    config_drop(f'[plugins."{pid}"]')
    shutil.rmtree(codex_home() / "plugins" / "cache" / market / name, ignore_errors=True)
    print(json.dumps({"pluginId": pid, "name": name, "marketplaceName": market}))
    return 0


def main(args: list[str]) -> int:
    if args[:1] in (["plugin"], ["login"]) and os.environ.get("FAKE_CODEX_LOG"):
        log({"argv": args})
    if args[:2] == ["login", "status"]:
        if os.environ.get("FAKE_CODEX_LOGIN") == "out":
            sys.stderr.write("Not logged in\n")
            return 1
        print("Logged in using an API key - sk-fake-***9z")
        return 0
    if args[:1] == ["plugin"]:
        return plugin(args[1:])
    if args[:1] == ["app-server"]:
        runpy.run_path(str(APP_SERVER), run_name="__main__")
        return 0
    if args[:2] == ["exec", "resume"]:
        thread = args[2]
        data = sys.stdin.buffer.read()
        prompt = data.decode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        log({"argv": args, "stdin": prompt, "stdin_sha256": digest, "cwd": str(Path.cwd())})
        here = Path.cwd()
        if "--skip-git-repo-check" not in args and not any(
            (folder / ".git").exists() for folder in (here, *here.parents)
        ):
            # As codex-cli 0.163.0 does outside a git repository (live codex-dispatch, T371).
            sys.stderr.write(
                "Not inside a trusted directory and --skip-git-repo-check was not specified.\n"
            )
            return 1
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
