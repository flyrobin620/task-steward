"""Messages one tsw session sends another through tsw (``session_send``, CX006 §5.4).

Codex threads have no messages between sessions, so tsw delivers a turn to the other thread
itself. Such a message is not the user's words: its first line is the marker
``<tsw-session-message id="…" from="…">`` and tsw keeps a digest of the whole text in the data
directory's ``cache/session-messages/<id>``. The UserPromptSubmit hook takes a prompt for another
session's message only when it starts with the marker and the digest kept for that id matches;
without a record, or with a different text, the prompt is the user's (a user typing the same
marker is never silently dropped). The record is a cache: losing it only makes a late message
count as the user's.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from pathlib import Path
from typing import Any

from tsw.home import Home
from tsw.storage.fs import atomic_write

DIR = Path("cache") / "session-messages"
_MARKER = re.compile(r'\A<tsw-session-message id="([A-Za-z0-9_-]{4,64})" from="([^"\n]{1,128})">\n')


def new_id() -> str:
    return "SM-" + secrets.token_hex(8)


def _normal(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def _digest(text: str) -> str:
    return hashlib.sha256(_normal(text).encode("utf-8")).hexdigest()


def compose(message_id: str, sender: str, body: str) -> str:
    """The text delivered: the marker line, then the message."""
    safe = sender.replace('"', "'").replace("\n", " ")[:128] or "?"
    return f'<tsw-session-message id="{message_id}" from="{safe}">\n{body}'


def record(home: Home, message_id: str, text: str) -> None:
    """Keep the digest of a message about to be delivered (before it can arrive)."""
    atomic_write(home.root / DIR / message_id, _digest(text).encode("ascii"))


def record_delivery(
    home: Home, message_id: str, *, to: str, sender: str, state: str, turn: dict[str, Any]
) -> None:
    """How a message's delivery went (``<id>.json`` next to its digest): the evidence a caller
    or a live check reads; a cache like the digest."""
    body = {"id": message_id, "to": to, "from": sender, "delivered": state, "turn": turn}
    atomic_write(
        home.root / DIR / f"{message_id}.json",
        (json.dumps(body, ensure_ascii=False) + "\n").encode("utf-8"),
    )


def delivered(home: Home, prompt: str) -> dict[str, str] | None:
    """The id and sender when ``prompt`` is a message tsw delivered from another session."""
    text = prompt.lstrip("\ufeff \t\r\n")
    found = _MARKER.match(text.replace("\r\n", "\n"))
    if found is None:
        return None
    try:
        kept = (home.root / DIR / found.group(1)).read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return None
    if kept != _digest(text):
        return None
    return {"id": found.group(1), "from": found.group(2)}
