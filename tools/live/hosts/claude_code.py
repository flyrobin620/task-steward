"""The Claude Code live driver (DN049 §3.8): Claude's scenarios run in ``tools/live.py`` itself,
which opens sessions with the Claude app's deep links (``tools/live_drive.py``). Nothing to
override here; the module says which host's scenarios ``tools/live.py`` runs as they are."""

from __future__ import annotations

HOST = "claude-code"
# The manifest entry kind of a session this host makes (``tools/live.py`` records them).
SESSION_KIND = "claude-session"
