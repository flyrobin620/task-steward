"""Live drivers by host (DN049 §3.8): ``tools/live/hosts/<host, - as _>.py``.

A scenario names its host (``host`` in ``tools/live/scenarios/<name>.json``, default
``claude-code``). A driver that defines ``run(argv) -> int`` runs its scenarios itself and may
import what it needs from ``tools/live.py``; one that does not leaves them to ``tools/live.py``,
as the Claude Code driver does. A second host adds its driver and its scenarios only.
"""
