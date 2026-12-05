"""Recorded shapes of the GitHub Copilot app's hook input (``hooks/``, CP001 §3), filled in for a
test: :func:`payload` reads one and replaces the placeholders in every string."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

HOOKS = Path(__file__).resolve().parent / "hooks"


def _fill(value: Any, values: dict[str, str]) -> Any:
    if isinstance(value, str):
        for key, text in values.items():
            value = value.replace("{" + key + "}", text)
        return value
    if isinstance(value, list):
        return [_fill(v, values) for v in cast("list[Any]", value)]
    if isinstance(value, dict):
        return {k: _fill(v, values) for k, v in cast("dict[str, Any]", value).items()}
    return value


def payload(name: str, **values: object) -> dict[str, Any]:
    """The recorded payload ``hooks/<name>.json`` with ``{key}`` placeholders filled."""
    raw = json.loads((HOOKS / f"{name}.json").read_text(encoding="utf-8"))
    return cast("dict[str, Any]", _fill(raw, {k: str(v) for k, v in values.items()}))
