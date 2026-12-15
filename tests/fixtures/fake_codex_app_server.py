"""A stand-in for ``codex app-server`` over stdio, for surface tests of the reviewer adapter.

Answers the requests ``tsw.review.codex`` and ``tsw.host.codex_threads`` send. The review answer
comes from the file named by ``FAKE_CODEX_ANSWERS`` (a JSON list, one entry per turn;
``"echo-pass"`` passes the head named in the prompt); every request is appended to
``FAKE_CODEX_LOG`` as one JSON line.

With ``FAKE_CODEX_THREADS`` (a JSON file ``{id: {originator, cwd, createdAt, updatedAt,
archived}}``) the stand-in keeps the user's Codex threads across processes, as codex-cli 0.163.0
did in the T372 probes (CX042): threads it starts are stored with the connection's client name
as originator; ``thread/list`` pages them by ``archived``; ``thread/archive`` of a thread with no
unarchived record and ``thread/unarchive`` of one not archived fail; an archived thread cannot be
resumed. Thread ids in ``FAKE_CODEX_FAIL_ARCHIVE`` (comma separated) fail to archive; archiving
the one in ``FAKE_CODEX_EXIT_ON_ARCHIVE`` ends the server.
"""

import json
import os
import re
import sys
import time
from pathlib import Path


def send(message: dict) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def next_answer(prompt: str) -> str:
    path = Path(os.environ["FAKE_CODEX_ANSWERS"])
    answers = json.loads(path.read_text(encoding="utf-8"))
    answer = answers.pop(0) if answers else "echo-pass"
    path.write_text(json.dumps(answers), encoding="utf-8")
    if answer == "echo-pass":
        head = re.search(r'"reviewed_head":"([^"]+)"', prompt)
        return json.dumps(
            {
                "verdict": "pass",
                "summary": "no findings",
                "reviewed_head": head.group(1) if head else "?",
                "findings": [],
            }
        )
    return answer if isinstance(answer, str) else json.dumps(answer)


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def save(path: Path, threads: dict) -> None:
    path.write_text(json.dumps(threads), encoding="utf-8")


def stateful(method: str, params: dict, mid: int, store: Path, originator: str) -> bool:
    """Answer a thread request from the stored threads; False when it is not one of those."""
    threads = load(store)
    thread_id = params.get("threadId")
    if method == "thread/start":
        thread_id = f"thread-{len(threads) + 1}"
        now = int(time.time())
        threads[thread_id] = {
            "originator": originator,
            "cwd": params.get("cwd"),
            "createdAt": now,
            "updatedAt": now,
            "archived": False,
        }
        save(store, threads)
        send({"id": mid, "result": {"thread": {"id": thread_id}, "model": params["model"]}})
    elif method == "thread/resume":
        if thread_id not in threads or threads[thread_id]["archived"]:
            send({"id": mid, "error": {"code": -32600, "message": f"no rollout for {thread_id}"}})
        else:
            send({"id": mid, "result": {"thread": {"id": thread_id}, "model": params["model"]}})
    elif method == "thread/archive" and thread_id == os.environ.get("FAKE_CODEX_EXIT_ON_ARCHIVE"):
        sys.exit(3)  # the server goes away mid-batch, without answering
    elif method == "thread/archive":
        failing = (os.environ.get("FAKE_CODEX_FAIL_ARCHIVE") or "").split(",")
        if thread_id in failing:
            send({"id": mid, "error": {"code": -32000, "message": "archive refused"}})
        elif thread_id not in threads or threads[thread_id]["archived"]:
            message = f"no rollout found for thread id {thread_id}"
            send({"id": mid, "error": {"code": -32600, "message": message}})
        else:
            threads[thread_id]["archived"] = True
            save(store, threads)
            send({"id": mid, "result": {}})
    elif method == "thread/unarchive":
        if thread_id not in threads or not threads[thread_id]["archived"]:
            message = f"no archived rollout found for thread id {thread_id}"
            send({"id": mid, "error": {"code": -32600, "message": message}})
        else:
            threads[thread_id]["archived"] = False
            save(store, threads)
            send({"id": mid, "result": {"thread": {"id": thread_id}}})
    elif method == "thread/list" and "searchTerm" not in params:
        wanted = bool(params.get("archived"))
        rows = [
            {"id": k, "source": "vscode", **{f: v[f] for f in v if f != "archived"}}
            for k, v in sorted(threads.items())
            if v["archived"] == wanted
        ]
        start = int(params.get("cursor") or 0)
        limit = min(int(params.get("limit") or 2), 2)  # small pages: callers must follow cursors
        page = rows[start : start + limit]
        after = str(start + limit) if start + limit < len(rows) else None
        send({"id": mid, "result": {"data": page, "nextCursor": after}})
    else:
        return False
    return True


def main() -> None:
    log = Path(os.environ["FAKE_CODEX_LOG"])
    store = Path(os.environ["FAKE_CODEX_THREADS"]) if os.environ.get("FAKE_CODEX_THREADS") else None
    originator = ""
    turns = 0
    names: dict[str, str] = {}  # thread/name/set, listed by thread/list (T369)
    started = 0
    for line in sys.stdin:
        if not line.strip():
            continue
        message = json.loads(line)
        with log.open("a", encoding="utf-8") as out:
            out.write(json.dumps(message) + "\n")
        if "id" not in message:
            continue
        method, params, mid = message["method"], message.get("params") or {}, message["id"]
        if method == "initialize":
            originator = str((params.get("clientInfo") or {}).get("name") or "")
        if store is not None and stateful(method, params, mid, store, originator):
            continue
        if method in ("thread/start", "thread/resume"):
            if method == "thread/start":
                started += 1
            thread = params.get("threadId", f"thread-{started}")
            send({"id": mid, "result": {"thread": {"id": thread}, "model": params["model"]}})
        elif method == "turn/start":
            turns += 1
            turn = f"turn-{turns}"
            # FAKE_CODEX_EARLY: the turn's notifications arrive before the turn/start response
            early = bool(os.environ.get("FAKE_CODEX_EARLY"))
            if os.environ.get("FAKE_CODEX_STALE"):  # a late item of an earlier turn comes first
                stale = {"type": "agentMessage", "phase": "final", "text": "stale answer"}
                send(
                    {
                        "method": "item/completed",
                        "params": {
                            "threadId": params["threadId"],
                            "turnId": "turn-0",
                            "item": stale,
                        },
                    }
                )
            if not early:
                send({"id": mid, "result": {"turn": {"id": turn}}})
            if barrier := os.environ.get("FAKE_CODEX_BARRIER"):
                marker = Path(barrier)
                marker.with_suffix(".tmp").write_text(str(os.getpid()), encoding="utf-8")
                marker.with_suffix(".tmp").replace(marker)
                deadline = time.monotonic() + float(os.environ["FAKE_CODEX_LIMIT"])
                while not marker.with_suffix(".release").exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
            text = next_answer(params["input"][0]["text"])
            thread = params["threadId"]
            item = {"type": "agentMessage", "phase": "final", "text": text}
            send(
                {
                    "method": "item/completed",
                    "params": {"threadId": thread, "turnId": turn, "item": item},
                }
            )
            done = {"id": turn, "status": "completed"}
            send({"method": "turn/completed", "params": {"threadId": thread, "turn": done}})
            if early:
                send({"id": mid, "result": {"turn": {"id": turn}}})
        elif method == "thread/name/set" and os.environ.get("FAKE_CODEX_FAIL_NAME"):
            send({"id": mid, "error": {"code": -32000, "message": "name rejected"}})
        elif method == "thread/name/set":
            names[params["threadId"]] = params["name"]
            send({"id": mid, "result": {}})
        elif method == "thread/list":
            term = params.get("searchTerm") or ""
            data = [
                {"id": t, "name": n, "cwd": None, "source": "vscode"}
                for t, n in names.items()
                if term in n
            ]
            send({"id": mid, "result": {"data": data, "nextCursor": None}})
        else:  # initialize, thread/unarchive, thread/archive, turn/interrupt
            send({"id": mid, "result": {}})


if __name__ == "__main__":
    main()
