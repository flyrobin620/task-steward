"""The ``codex-dispatch`` live check D3 (``tools/live.py``): the wake counts only with an accepted
delivery whose turn ran to its end in the main session's thread (T371 review r1 F6). The live
run itself needs real Codex and is not run here."""

from __future__ import annotations

import json
from pathlib import Path

from tools import live

ORCH = "thread-orch"


def delivery(
    home: Path, message_id: str, state: str, events: list[str], *, via: str = "exec"
) -> None:
    folder = home / "cache" / "session-messages"
    folder.mkdir(parents=True, exist_ok=True)
    log = f"cache/codex-turns/{ORCH}/{message_id}.jsonl"
    (home / log).parent.mkdir(parents=True, exist_ok=True)
    (home / log).write_text("".join(json.dumps({"type": e}) + "\n" for e in events), "utf-8")
    (folder / message_id).write_text("digest", encoding="ascii")
    record = {
        "id": message_id,
        "to": ORCH,
        "from": "thread-worker",
        "delivered": state,
        "turn": {"via": via, "accepted": state != "failed", "log": log},
    }
    (folder / f"{message_id}.json").write_text(json.dumps(record), encoding="utf-8")


def test_a_failed_delivery_is_no_wake(tmp_path: Path) -> None:
    delivery(tmp_path, "SM-1", "failed", ["thread.started"])
    ok, evidence = live.wake_delivered(tmp_path, ORCH)
    assert not ok and evidence["deliveries"][0]["delivered"] == "failed"


def test_cache_files_alone_are_no_wake(tmp_path: Path) -> None:
    delivery(tmp_path, "SM-1", "accepted", ["thread.started", "turn.started"])  # never completed
    delivery(tmp_path, "SM-2", "queued", ["turn.started", "turn.completed"], via="queue")
    assert live.wake_delivered(tmp_path, ORCH)[0] is False
    assert live.wake_delivered(tmp_path / "nothing", ORCH) == (False, {"deliveries": []})


def test_an_accepted_delivery_whose_turn_completed_is_the_wake(tmp_path: Path) -> None:
    delivery(tmp_path, "SM-1", "accepted", ["thread.started", "turn.started", "turn.completed"])
    assert live.wake_delivered(tmp_path, ORCH)[0] is True
    assert live.wake_delivered(tmp_path, "another-thread")[0] is False
