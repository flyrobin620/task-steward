"""What remains of the Codex host after T371 was withdrawn (decision 0005): reading the calling
session from an MCP call's ``_meta`` (T369, CX011), for a server registered with
``TSW_HOST=codex`` (DN049 §3.3). There is no Codex host integration in this version.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from tsw.plugins.api import PLUGIN_API, CallIdentity, Registration


def call_identity(env: Mapping[str, str], meta: object) -> CallIdentity | None:
    """The thread Codex names in every ``tools/call``: ``_meta.threadId`` (and
    ``x-codex-turn-metadata.thread_id``). The host writes ``_meta``, not the model, so it is as
    trustworthy as the environment variable is for Claude Code. Anything else yields None."""
    del env
    if not isinstance(meta, dict):
        return None
    fields = cast("dict[str, Any]", meta)
    candidates: list[Any] = [fields.get("threadId")]
    turn: Any = fields.get("x-codex-turn-metadata")
    if isinstance(turn, dict):
        candidates.append(cast("dict[str, Any]", turn).get("thread_id"))
    for value in candidates:
        if isinstance(value, str) and value.strip() and len(value) <= 128:
            return CallIdentity(session_id=value.strip())
    return None


def register() -> Registration:
    return Registration(
        name="tsw-codex",
        plugin_api=PLUGIN_API,
        call_identities={"codex": call_identity},
    )
