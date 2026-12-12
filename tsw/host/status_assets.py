"""Style, script and colours of the STATUS page, kept apart from the renderer.

The page is a single offline file: ``status.css`` and ``status.js`` (next to this module) are
inlined, and the Content-Security-Policy admits only that script, by its SHA-256, so a task title
or an output reference can never run code in the page. Without the script every card is still
shown, grouped by status; the script adds filtering, search, sorting, regrouping, folding and the
theme switch, and keeps the choices in the URL fragment and local storage.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
from dataclasses import dataclass
from pathlib import Path

_HERE = Path(__file__).resolve().parent

# Status colours: the hue tells the state, the strongest hues mark what waits on the user.
STATUS_COLORS = {
    "waiting_user": "#e11d48",
    "verifying": "#7c3aed",
    "in_progress": "#2563eb",
    "dispatching": "#0891b2",
    "paused": "#d97706",
    "ready": "#0d9488",
    "waiting_dependency": "#64748b",
    "intake": "#db2777",
    "done": "#ea580c",
    "accepted": "#16a34a",
    "cancelled": "#6b7280",
    "archived": "#6b7280",
}
KIND_COLORS = {"research": "#8b5cf6", "design": "#ec4899", "code": "#0ea5e9"}
# Repository hues, picked by a stable hash of the name so a repository keeps its colour.
REPO_HUES = (212, 158, 276, 24, 332, 188, 96, 250, 4, 44, 300, 136)

COLORS_CSS = "\n".join(
    [f".st-{k}{{--c:{v}}}" for k, v in STATUS_COLORS.items()]
    + [f".k-{k} .chip.kind,.pick.k-{k},.group.k-{k}{{--c:{v}}}" for k, v in KIND_COLORS.items()]
)

CSS = (_HERE / "status.css").read_text(encoding="utf-8")
APP_CSS = CSS + COLORS_CSS
SCRIPT = (_HERE / "status.js").read_text(encoding="utf-8")
SCRIPT_HASH = "sha256-" + base64.b64encode(hashlib.sha256(SCRIPT.encode("utf-8")).digest()).decode()
CSP = (
    "default-src 'none'; "
    f"script-src '{SCRIPT_HASH}'; "
    "style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"
)
# The STATUS app (DN022 §13.2) serves its stylesheet and scripts at fingerprinted /assets/* URLs.
# Scripts keep hash-only script-src (matched via SRI integrity attributes, never adding 'self'),
# while style-src adds 'self' for the external stylesheet alongside inline repo-hue rules.
APP_SCRIPT = (_HERE / "status_app.js").read_text(encoding="utf-8")
APP_SCRIPT_HASH = (
    "sha256-" + base64.b64encode(hashlib.sha256(APP_SCRIPT.encode("utf-8")).digest()).decode()
)
APP_CSP = (
    "default-src 'none'; "
    f"script-src '{SCRIPT_HASH}' '{APP_SCRIPT_HASH}'; connect-src 'self'; manifest-src 'self'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; form-action 'none'"
)


@dataclass(frozen=True)
class StaticAsset:
    """One fingerprinted product asset served by the Dashboard app at ``/assets/<name>``."""

    name: str
    path: str
    content_type: str
    body: bytes
    gzip_body: bytes
    etag: str
    integrity: str


def _make_asset(stem: str, ext: str, text: str, content_type: str) -> StaticAsset:
    body = text.encode("utf-8")
    digest = hashlib.sha256(body).digest()
    fingerprint = digest.hex()[:12]
    name = f"{stem}.{fingerprint}.{ext}"
    integrity = "sha256-" + base64.b64encode(digest).decode()
    gzip_body = gzip.compress(body, compresslevel=9, mtime=0)
    return StaticAsset(
        name=name,
        path=f"/assets/{name}",
        content_type=content_type,
        body=body,
        gzip_body=gzip_body,
        etag=f'"{fingerprint}"',
        integrity=integrity,
    )


CSS_ASSET = _make_asset("status", "css", APP_CSS, "text/css; charset=utf-8")
SCRIPT_ASSET = _make_asset("status", "js", SCRIPT, "application/javascript; charset=utf-8")
APP_SCRIPT_ASSET = _make_asset(
    "status_app", "js", APP_SCRIPT, "application/javascript; charset=utf-8"
)
ASSETS: dict[str, StaticAsset] = {a.path: a for a in (CSS_ASSET, SCRIPT_ASSET, APP_SCRIPT_ASSET)}
ASSETS_VERSION = hashlib.sha256(
    "|".join(a.name for a in (CSS_ASSET, SCRIPT_ASSET, APP_SCRIPT_ASSET)).encode("ascii")
).hexdigest()[:12]


def asset(path: str) -> StaticAsset | None:
    """The fingerprinted static asset at ``path`` (``/assets/...``), else None."""
    return ASSETS.get(path)
