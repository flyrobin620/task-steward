"""A stand-in for ``codex app-server`` over stdio, for surface tests of the reviewer adapter.

Answers the requests ``tsw.review.codex`` and ``tsw.host.codex_threads`` send. The review answer
comes from the file named by ``FAKE_CODEX_ANSWERS`` (a JSON list, one entry per turn;
``"echo-pass"`` passes the head named in the prompt); every request is appended to
``FAKE_CODEX_LOG`` as one JSON line.

With ``FAKE_CODEX_STATE`` (a JSON file) the threads outlive the process, as Codex keeps them in
its thread store (CX006 §5): each one's folder, name, first user message (``preview``, set by
the ``codex exec resume`` stand-in in ``fake_codex.py``) and whether it is archived, plus the
sidebar sections. ``thread/list`` with ``cwd`` then lists only threads of that folder that ran a
turn (measured M3: a thread is not listed before its first turn). ``FAKE_CODEX_FAIL`` names
methods that answer with an error (comma-separated).
"""

import json
import os
import re
import sys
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


class State:
    """Threads and sections, kept in ``FAKE_CODEX_STATE`` when it is set."""

    def __init__(self) -> None:
        raw = os.environ.get("FAKE_CODEX_STATE")
        self.path = Path(raw) if raw else None
        self.data: dict = {"started": 0, "threads": {}, "sections": []}
        if self.path is not None and self.path.is_file():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))

    def save(self) -> None:
        if self.path is not None:
            self.path.write_text(json.dumps(self.data), encoding="utf-8")

    @property
    def threads(self) -> dict:
        return self.data["threads"]


def main() -> None:
    log = Path(os.environ["FAKE_CODEX_LOG"])
    failing = {m for m in (os.environ.get("FAKE_CODEX_FAIL") or "").split(",") if m}
    state = State()
    kept = state.path is not None
    turns = 0
    for line in sys.stdin:
        if not line.strip():
            continue
        message = json.loads(line)
        with log.open("a", encoding="utf-8") as out:
            out.write(json.dumps(message) + "\n")
        if "id" not in message:
            continue
        method, params, mid = message["method"], message.get("params") or {}, message["id"]
        if method in failing or (
            method == "thread/name/set" and os.environ.get("FAKE_CODEX_FAIL_NAME")
        ):
            send({"id": mid, "error": {"code": -32000, "message": f"{method} rejected"}})
        elif method in ("thread/start", "thread/resume"):
            if method == "thread/start":
                state.data["started"] += 1
                thread = f"thread-{state.data['started']}"
                state.threads[thread] = {
                    "name": None,
                    "cwd": params.get("cwd") if kept else None,
                    "preview": "",
                    "archived": False,
                    "sandbox": params.get("sandbox"),
                    "approvalPolicy": params.get("approvalPolicy"),
                }
                state.save()
            else:
                thread = params["threadId"]
            send({"id": mid, "result": {"thread": {"id": thread}, "model": params.get("model")}})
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
        elif method == "thread/name/set":
            state.threads.setdefault(params["threadId"], {"cwd": None, "preview": ""})
            state.threads[params["threadId"]]["name"] = params["name"]
            state.save()
            send({"id": mid, "result": {}})
        elif method == "thread/read":
            found = state.threads.get(params["threadId"])
            if found is None:
                send({"id": mid, "error": {"code": -32600, "message": "thread not found"}})
            else:
                shown = {
                    "id": params["threadId"],
                    **{k: found.get(k) for k in ("name", "cwd", "preview", "archived")},
                }
                send({"id": mid, "result": {"thread": shown}})
        elif method == "thread/list":
            if "cwd" in params:
                data = [
                    {
                        "id": t,
                        "name": v.get("name"),
                        "cwd": v.get("cwd"),
                        "preview": v.get("preview"),
                    }
                    for t, v in state.threads.items()
                    if v.get("cwd") == params["cwd"] and v.get("preview") and not v.get("archived")
                ]
            else:
                term = params.get("searchTerm") or ""
                data = [
                    {"id": t, "name": v.get("name"), "cwd": v.get("cwd"), "source": "vscode"}
                    for t, v in state.threads.items()
                    if v.get("name") and term in v["name"]
                ]
            send({"id": mid, "result": {"data": data, "nextCursor": None}})
        elif method == "threadSection/create":
            section = f"section-{len(state.data['sections']) + 1}"
            state.data["sections"].append({"id": section, "name": params.get("name")})
            state.save()
            send({"id": mid, "result": {"section": {"id": section, "name": params.get("name")}}})
        elif method == "threadSection/list":
            send({"id": mid, "result": {"data": state.data["sections"]}})
        elif method == "thread/section/move":
            known = {s["id"] for s in state.data["sections"]}
            if params.get("sectionId") not in known:
                send({"id": mid, "error": {"code": -32600, "message": "section not found"}})
            else:
                state.threads.setdefault(params["threadId"], {})["section"] = params["sectionId"]
                state.save()
                send({"id": mid, "result": {}})
        elif method == "thread/archive":
            if params.get("threadId") in state.threads:
                state.threads[params["threadId"]]["archived"] = True
                state.save()
            send({"id": mid, "result": {}})
        else:  # initialize, thread/unarchive, turn/interrupt
            send({"id": mid, "result": {}})


if __name__ == "__main__":
    main()
