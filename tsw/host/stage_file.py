"""Deterministic staging of user-facing files into a host session's ``files/`` directory
(CP029 §2, DN049 §10).

In hosts like GitHub Copilot app (``HostCaps.session_files == True``), Markdown links to local
absolute paths cannot open inside the app, while relative links open files placed in the session's
own ``files/`` folder; meanwhile the workdeck portal rewrites local absolute paths under the data
directory's ``work/``, ``runs/`` or ``legacy/`` via ``manifest.files`` (workdeck DN005 §11.5).

:func:`stage_file` deterministically validates boundaries (no secret dir, no ``.git`` or hidden
segments, no path traversal, no symlink/junction escape, size and asset limits), mirrors worker
worktree files into ``work/<task>/<attempt>/`` top-level when needed so workdeck can open them,
copies relative Markdown/HTML assets (images, CSS, fonts), atomically writes the session ``files/``
copy, and returns the exact two-link Markdown snippet.
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from tsw.errors import rejected
from tsw.home import Home
from tsw.host.identity import Identity, within
from tsw.plugins.api import HostIntegration

# Dashboard token folder name (duplicated here so MCP never imports dashboard_service): stage_file
# never copies from it.
SECRET_DIR = "tsw-dashboard-secret"

MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MiB per staged file or asset
MAX_ASSETS = 100
_REPLACE_DEADLINE = 5.0  # seconds to retry PermissionError on Windows replace (F3)
ASSET_EXTS = frozenset(
    {
        ".css",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".svg",
        ".ico",
        ".bmp",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
    }
)
DOCUMENT_EXTS = frozenset({".md", ".html", ".htm"})
_WINDOWS_RESERVED = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_MD_IMAGE_RE = re.compile(
    r"!\[[^\]]*\]\(\s*(?:<([^>\r\n]+)>|([^\s)]+))(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)"
)
_HTML_IMG_RE = re.compile(
    r"""<img\b[^>]*?\bsrc\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s"'=<>`]+))""",
    re.IGNORECASE,
)
_HTML_LINK_RE = re.compile(
    r"""<link\b[^>]*?\bhref\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s"'=<>`]+))""",
    re.IGNORECASE,
)


def _norm_case(path: str) -> str:
    return os.path.normcase(path)


def _is_reparse_or_link(path: Path) -> bool:
    """True when ``path`` exists as a symlink or Windows directory junction / reparse point."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if path.is_symlink():
        return True
    # Windows directory junctions are reparse points that is_symlink may not flag on all
    # Python versions: check st_reparse_tag / file attributes when present.
    reparse_tag = getattr(st, "st_reparse_tag", 0)
    if reparse_tag:
        return True
    file_attrs = getattr(st, "st_file_attributes", 0)
    reparse_attr = getattr(os, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(file_attrs & reparse_attr)


def _lexical_abs(path: Path) -> Path:
    """Lexical absolute path with ``..`` collapsed without following symlinks."""
    base = path if path.is_absolute() else Path.cwd() / path
    return Path(os.path.normpath(base))


def _relative_parts(target: Path, root: Path) -> tuple[str, ...] | None:
    """Path segments of ``target`` relative to ``root`` using OS case folding (F2, CP029).

    ``Path.relative_to`` is case-sensitive even on Windows, which rejects valid paths whose drive
    letter or directory casing differs from the configured root.
    """
    t_parts, r_parts = target.parts, root.parts
    if len(t_parts) < len(r_parts):
        return None
    for t_seg, r_seg in zip(t_parts, r_parts, strict=False):
        if _norm_case(t_seg) != _norm_case(r_seg):
            return None
    return t_parts[len(r_parts) :]


def is_safe_subpath(target: Path, root: Path, *, check_root_ancestors: int = 0) -> bool:
    """Whether ``target`` (which may not exist yet) stays strictly within ``root`` without any
    existing symlink or junction along the path inside ``root`` (and optionally
    ``check_root_ancestors`` levels leading into ``root``, e.g. ``session-state/<sid>/files``)."""
    try:
        if "\x00" in str(target) or "\x00" in str(root):
            return False
        abs_root = _lexical_abs(root)
        abs_target = _lexical_abs(target)
        rel_parts = _relative_parts(abs_target, abs_root)
        if rel_parts is None:
            return False
        # Verify the last ``check_root_ancestors`` levels ending at ``abs_root`` are not links.
        check_chain: list[Path] = []
        cursor = abs_root
        for _ in range(max(0, check_root_ancestors)):
            check_chain.append(cursor)
            if cursor.parent == cursor:
                break
            cursor = cursor.parent
        anchor_parent = cursor
        for node in reversed(check_chain):
            if _is_reparse_or_link(node):
                return False
        # Compute real path of the highest existing ancestor up to abs_root.
        if abs_root.exists():
            base_real = abs_root.resolve()
        elif anchor_parent.exists():
            tail = _relative_parts(abs_root, anchor_parent)
            base_real = anchor_parent.resolve().joinpath(*tail) if tail is not None else abs_root
        else:
            base_real = abs_root
        walk = abs_root
        for part in rel_parts:
            walk = walk / part
            if _is_reparse_or_link(walk):
                return False
            if walk.exists() and not within(walk.resolve(), base_real):
                return False
        if abs_target.exists():
            if _is_reparse_or_link(abs_target):
                return False
            if not within(abs_target.resolve(), base_real):
                return False
        return True
    except (OSError, ValueError):
        return False


def _within_lexical(target: Path, root: Path) -> bool:
    return _relative_parts(target, root) is not None


def _has_forbidden_parts(parts: Sequence[str]) -> bool:
    forbidden = {".git", SECRET_DIR.lower()}
    for part in parts:
        low = part.lower()
        if not part or part in (".", "..") or part.startswith(".") or low in forbidden:
            return True
    return False


def validate_dest_name(name: str) -> str:
    """Validate a single-segment destination file name for ``files/`` and ``work/`` top-level."""
    cleaned = name.strip()
    if not cleaned:
        raise rejected("目标文件名不能为空", reason="invalid_name")
    if any(ch in cleaned for ch in ("/", "\\", ":", "\x00")) or any(
        ord(ch) < 32 or ord(ch) == 127 for ch in cleaned
    ):
        raise rejected(
            f"目标文件名 {cleaned!r} 必须是单段文件名，不能包含路径分隔符、冒号或控制字符",
            reason="invalid_name",
        )
    if cleaned in (".", "..") or cleaned.startswith("."):
        raise rejected(
            f"目标文件名 {cleaned!r} 不能为 .、.. 或以 . 开头",
            reason="invalid_name",
        )
    stem = cleaned.split(".", 1)[0].lower()
    if stem in _WINDOWS_RESERVED:
        raise rejected(f"目标文件名 {cleaned!r} 为系统保留名称", reason="invalid_name")
    return cleaned


def _allowed_source_roots(home: Home, who: Identity) -> tuple[Path, ...]:
    if who.role == "worker":
        return tuple(who.writable_roots)
    if who.role == "orchestrator":
        return (home.root / "work", home.root / "runs", home.root / "legacy")
    return ()


def _resolve_source(raw_path: str, home: Home, who: Identity, cwd: Path) -> tuple[Path, Path]:
    """Resolve ``raw_path`` and return ``(abs_source, matching_root)`` after security checks."""
    if not raw_path or not raw_path.strip():
        raise rejected("path 不能为空", reason="invalid_path")
    if "\x00" in raw_path:
        raise rejected("path 不能包含空字符", reason="invalid_path")
    roots = _allowed_source_roots(home, who)
    if not roots:
        raise rejected("当前角色不允许使用 stage_file", reason="role_denied", role=who.role)
    candidate = Path(raw_path.strip())
    if not candidate.is_absolute():
        if who.role == "orchestrator":
            candidate = home.root / candidate
        else:
            first = cwd / candidate
            if first.exists():
                candidate = first
            elif who.task_id and who.attempt:
                candidate = home.root / "work" / who.task_id / who.attempt / candidate
            else:
                candidate = first
    abs_src = _lexical_abs(candidate)
    secret_low = SECRET_DIR.lower()
    if any(part.lower() == secret_low for part in abs_src.parts):
        raise rejected("stage_file 不同步 Dashboard 令牌目录中的文件", reason="secret_denied")
    matched_root: Path | None = None
    for root in roots:
        abs_root = _lexical_abs(root)
        if _within_lexical(abs_src, abs_root):
            matched_root = abs_root
            break
    if matched_root is None:
        allowed_text = "、".join(str(r) for r in roots)
        raise rejected(
            f"源文件不在允许同步的目录内（允许范围：{allowed_text}）",
            reason="source_out_of_scope",
            path=str(abs_src),
        )
    if not is_safe_subpath(abs_src, matched_root):
        raise rejected(
            "源文件路径包含符号链接、目录联接或越界路径，已拒绝",
            reason="symlink_escape",
            path=str(abs_src),
        )
    rel_parts = _relative_parts(abs_src, matched_root)
    if rel_parts is None or _has_forbidden_parts(rel_parts):
        raise rejected(
            "禁止同步 .git 目录或以 . 开头的隐藏路径中的文件",
            reason="forbidden_path",
            path=str(abs_src),
        )
    if not abs_src.exists() or not abs_src.is_file():
        raise rejected("源文件不存在或不是普通文件", reason="source_missing", path=str(abs_src))
    size = abs_src.stat().st_size
    if size > MAX_FILE_BYTES:
        raise rejected(
            f"源文件大小超过上限（{MAX_FILE_BYTES // (1024 * 1024)} MiB）",
            reason="file_too_large",
            size=size,
        )
    return abs_src, matched_root


def _validate_namespace_segment(segment: str) -> str:
    """Validate an orchestrator namespace segment without altering it via ``strip()``."""
    validated = validate_dest_name(segment)
    if validated != segment:
        raise rejected(
            f"来源目录段 {segment!r} 包含首尾空白，拒绝映射到合并的命名空间目录",
            reason="invalid_name",
        )
    return validated


def orchestrator_namespace(home: Home, src: Path) -> Path:
    """Compute the isolated subdirectory inside ``files/`` for an orchestrator-staged file
    (CP029 §2, F-T439-1) so documents and relative assets from different tasks never collide:

    - ``runs/<task>/<attempt>/[sub...]/<file>`` -> ``<task>-<attempt>/[sub...]``
    - ``work/<task>/<attempt>/[sub...]/<file>`` -> ``work-<task>-<attempt>/[sub...]``
    - ``legacy/[sub...]/<file>`` -> ``legacy/[sub...]``
    - shallower paths under ``runs/`` or ``work/`` -> ``runs/[sub...]`` or ``work/[sub...]``
    """
    canonical_src = src.resolve()
    for top in ("runs", "work", "legacy"):
        raw_base = _lexical_abs(home.root / top)
        base = raw_base.resolve() if raw_base.exists() else raw_base
        rel_parts = _relative_parts(canonical_src, base)
        if rel_parts is None or not rel_parts:
            continue
        if top == "runs":
            if len(rel_parts) >= 3:
                segments = (f"{rel_parts[0]}-{rel_parts[1]}", *rel_parts[2:-1])
            else:
                segments = ("runs", *rel_parts[:-1])
        elif top == "work":
            if len(rel_parts) >= 3:
                segments = (f"work-{rel_parts[0]}-{rel_parts[1]}", *rel_parts[2:-1])
            else:
                segments = ("work", *rel_parts[:-1])
        else:
            segments = ("legacy", *rel_parts[:-1])
        return Path(*(_validate_namespace_segment(seg) for seg in segments))
    raise rejected(
        "无法为主会话文件计算隔离命名空间目录（源文件不在 work/、runs/ 或 legacy/ 内）",
        reason="source_out_of_scope",
        path=str(canonical_src),
    )


def _default_dest_name(src: Path) -> str:
    """Default single-segment filename in the target staging directory."""
    return src.resolve().name


def extract_relative_assets(text: str) -> list[str]:
    """Extract unique relative local asset references from Markdown or HTML text."""
    seen: list[str] = []
    raw_refs: list[str] = []
    for match in _MD_IMAGE_RE.finditer(text):
        ref = match.group(1) or match.group(2)
        if ref:
            raw_refs.append(ref)
    for pattern in (_HTML_IMG_RE, _HTML_LINK_RE):
        for match in pattern.finditer(text):
            ref = match.group(1) or match.group(2) or match.group(3)
            if ref:
                raw_refs.append(ref)
    for ref in raw_refs:
        cleaned = ref.strip()
        if not cleaned or cleaned.startswith(("#", "//", "/", "\\")):
            continue
        if _SCHEME_RE.match(cleaned):
            continue
        # Strip query string and fragment before decoding.
        cleaned = cleaned.split("#", 1)[0].split("?", 1)[0].strip()
        if not cleaned:
            continue
        decoded = unquote(cleaned)
        if decoded not in seen:
            seen.append(decoded)
    return seen


def _validate_asset_rel(ref: str) -> tuple[Path | None, str | None]:
    """Validate a relative asset reference; returns ``(rel_path, skip_reason)``."""
    if "\x00" in ref or any(ord(ch) < 32 or ord(ch) == 127 for ch in ref):
        return None, "invalid_chars"
    normalized = ref.replace("\\", "/")
    if normalized.startswith("/") or ":" in normalized:
        return None, "absolute_or_drive"
    parts = [p for p in normalized.split("/") if p and p != "."]
    if not parts:
        return None, "empty"
    forbidden = {".git", SECRET_DIR.lower()}
    if any(p == ".." or p.startswith(".") or p.lower() in forbidden for p in parts):
        return None, "forbidden_segment"
    rel = Path(*parts)
    if rel.suffix.lower() not in ASSET_EXTS:
        return None, "unsupported_extension"
    return rel, None


def _reject_existing_link(path: Path) -> None:
    """Reject writing over an existing symlink, junction, or multi-hardlink file (F1)."""
    if not path.exists() and not _is_reparse_or_link(path):
        return
    if _is_reparse_or_link(path):
        raise rejected(
            "目标路径是符号链接或目录联接，已拒绝写入",
            reason="target_escape",
            path=str(path),
        )
    try:
        st = os.lstat(path)
    except OSError:
        return
    if st.st_nlink > 1:
        raise rejected(
            "目标路径存在硬链接（指向其他文件），已拒绝写入",
            reason="target_hardlink",
            path=str(path),
        )


def _fsync_dir(path: Path) -> None:
    """Flush directory entry updates on POSIX (Windows does not support fsync on directories)."""
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _safe_write_bytes(
    target: Path, root: Path, data: bytes, *, check_root_ancestors: int = 0
) -> None:
    """Atomically write ``data`` to ``target`` using an exclusively created unpredictable temp
    file (``O_CREAT | O_EXCL``), retrying transient Windows ``PermissionError`` while re-checking
    symlink/hardlink safety on each attempt, and fsyncing the parent directory (F1, F3, CP029)."""
    if not is_safe_subpath(target, root, check_root_ancestors=check_root_ancestors):
        raise rejected(
            "目标路径存在符号链接、目录联接或越界风险，已拒绝写入",
            reason="target_escape",
            path=str(target),
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    # Re-verify after mkdir in case an ancestor was swapped.
    if not is_safe_subpath(target, root, check_root_ancestors=check_root_ancestors):
        raise rejected(
            "目标目录校验未通过（可能存在符号链接逃逸）",
            reason="target_escape",
            path=str(target),
        )
    _reject_existing_link(target)
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    tmp: Path | None = None
    fd = -1
    for _ in range(16):
        candidate = target.parent / f".tsw-stage-{secrets.token_hex(12)}.tmp"
        try:
            fd = os.open(candidate, flags, 0o600)
            tmp = candidate
            break
        except FileExistsError:
            continue
    if tmp is None or fd < 0:
        raise rejected("无法独占创建临时文件", reason="temp_create_failed", path=str(target))
    try:
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        deadline = time.monotonic() + _REPLACE_DEADLINE
        while True:
            st_tmp = os.lstat(tmp)
            if _is_reparse_or_link(tmp) or st_tmp.st_nlink != 1:
                raise rejected("临时文件异常（非独占普通文件），已拒绝替换", reason="target_escape")
            if not is_safe_subpath(target, root, check_root_ancestors=check_root_ancestors):
                raise rejected("目标路径校验未通过，已拒绝替换", reason="target_escape")
            _reject_existing_link(target)
            try:
                tmp.replace(target)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
        _fsync_dir(target.parent)
    except Exception:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _format_local_url(path: Path) -> str:
    return quote(path.as_posix(), safe="/:+-_.~")


def stage_file(
    home: Home,
    who: Identity,
    host: HostIntegration,
    *,
    env: Mapping[str, str],
    cwd: Path,
    raw_path: str,
    name: str | None = None,
) -> dict[str, Any]:
    """Stage ``raw_path`` into the calling session's ``files/`` directory and return two links
    (CP029 §2): a relative link for the Copilot app and a local path link for the workdeck
    portal."""
    if not host.capabilities().session_files:
        raise rejected(
            f"当前宿主 {host.name} 未启用会话 files/ 目录，不需要 stage_file",
            reason="unsupported_host",
            host=host.name,
        )
    if who.role not in ("worker", "orchestrator") or not who.session_id:
        raise rejected("当前会话身份不允许使用 stage_file", reason="role_denied", role=who.role)
    if who.role == "worker" and not who.cwd_consistent:
        raise rejected("会话目录与 attempt 的执行目录不一致，拒绝同步文件", reason="cwd_mismatch")
    files_dir = host.session_files_dir(who.session_id, env)
    if files_dir is None:
        raise rejected(
            "无法确定当前会话的 files/ 目录（session_id 无效或缺失）",
            reason="session_files_unavailable",
        )
    abs_files_dir = _lexical_abs(files_dir)
    # Verify session-state/<session_id> and files/ themselves are not symlink/junction escapes.
    if not is_safe_subpath(abs_files_dir, abs_files_dir, check_root_ancestors=2):
        raise rejected(
            "当前会话的 files/ 目录存在符号链接或目录联接，已拒绝写入",
            reason="session_files_escape",
        )

    abs_src, src_root = _resolve_source(raw_path, home, who, cwd)
    chosen = name if name is not None else _default_dest_name(abs_src)
    dest_name = validate_dest_name(chosen)
    namespace: Path | None = (
        orchestrator_namespace(home, abs_src) if who.role == "orchestrator" else None
    )
    data = abs_src.read_bytes()

    # Determine workdeck local path and whether to mirror into work/<task>/<attempt>/ top-level.
    mirrored_to_work = False
    work_dir: Path | None = None
    if who.role == "worker":
        if not who.task_id or not who.attempt:
            raise rejected("worker 缺少任务或 attempt 信息", reason="missing_attempt")
        work_dir = _lexical_abs(home.root / "work" / who.task_id / who.attempt)
        already_top_level = _norm_case(str(abs_src.parent)) == _norm_case(
            str(work_dir)
        ) and not _is_reparse_or_link(abs_src)
        if already_top_level:
            local_target = abs_src.resolve()
        else:
            mirror_target = work_dir / dest_name
            _safe_write_bytes(mirror_target, work_dir, data)
            local_target = mirror_target.resolve()
            mirrored_to_work = True
    else:
        local_target = abs_src.resolve()

    # Write main file into session files/ (under namespace subdir for orchestrator, CP029 §2).
    files_stage_dir = abs_files_dir / namespace if namespace is not None else abs_files_dir
    files_target = files_stage_dir / dest_name
    _safe_write_bytes(files_target, abs_files_dir, data, check_root_ancestors=2)

    # Copy relative assets referenced by Markdown / HTML documents into the same staging directory.
    copied_assets: list[str] = []
    skipped_assets: list[dict[str, str]] = []
    if abs_src.suffix.lower() in DOCUMENT_EXTS:
        text = data.decode("utf-8", errors="replace")
        refs: Sequence[str] = extract_relative_assets(text)
        for idx, ref in enumerate(refs):
            if idx >= MAX_ASSETS:
                skipped_assets.append({"path": ref, "reason": "asset_limit_exceeded"})
                continue
            rel, reason = _validate_asset_rel(ref)
            if rel is None:
                skipped_assets.append({"path": ref, "reason": reason or "invalid"})
                continue
            asset_src = _lexical_abs(abs_src.parent / rel)
            if not _within_lexical(asset_src, src_root) or not is_safe_subpath(asset_src, src_root):
                skipped_assets.append({"path": ref, "reason": "outside_source_root"})
                continue
            if not asset_src.exists() or not asset_src.is_file():
                skipped_assets.append({"path": ref, "reason": "missing"})
                continue
            if asset_src.stat().st_size > MAX_FILE_BYTES:
                skipped_assets.append({"path": ref, "reason": "file_too_large"})
                continue
            asset_bytes = asset_src.read_bytes()
            _safe_write_bytes(
                files_stage_dir / rel, abs_files_dir, asset_bytes, check_root_ancestors=2
            )
            if mirrored_to_work and work_dir is not None:
                _safe_write_bytes(work_dir / rel, work_dir, asset_bytes)
            copied_assets.append(rel.as_posix())

    rel_target = namespace / dest_name if namespace is not None else Path(dest_name)
    rel_display = rel_target.as_posix()
    relative_link = "/".join(quote(seg, safe="-_.~") for seg in rel_target.parts)
    local_link = _format_local_url(local_target)
    markdown = f"[{rel_display}]({relative_link})（[workdeck]({local_link})）"
    return {
        "files_path": str(files_target),
        "relative_link": relative_link,
        "local_path": local_target.as_posix(),
        "markdown": markdown,
        "namespace": namespace.as_posix() if namespace is not None else "",
        "mirrored_to_work": mirrored_to_work,
        "copied_assets": copied_assets,
        "skipped_assets": skipped_assets,
    }
