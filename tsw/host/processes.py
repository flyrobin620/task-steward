"""The processes of this user on this machine, for the update on closing Claude app (T398).

CC006 §11.6: the Dashboard service finds Claude app's main process, waits until it exits, then
checks that the sessions' tsw MCP servers have ended and that no worker process is left. On
Windows this reads the process table through the Win32 API (ctypes, standard library only): the
image path and command line of every process of the same user (``PROCESS_QUERY_LIMITED_
INFORMATION`` is enough, no administrator), and waits on process handles (``SYNCHRONIZE``).

The process table is a platform outside this repository. ``TSW_PROCESSES`` points a test at a
stand-in: a JSON file holding ``{"processes": [{"pid", "image", "command", "started"}]}``, read
again on each call, so a test changes what the watcher sees by rewriting it; waiting on a
stand-in polls the file. Elsewhere than Windows, and without a stand-in, there is no table: the
watcher does not run (DN006 §9.8.3).
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

PROCESSES_ENV = "TSW_PROCESSES"
_STANDIN_POLL_SECONDS = 0.05


@dataclass(frozen=True)
class Proc:
    """One process: its id, image path, command line and start (seconds since the epoch); the
    path and command line are None when they cannot be read (another user's process)."""

    pid: int
    image: str | None
    command: str | None
    started: float | None


def supported(env: Mapping[str, str]) -> bool:
    return bool(env.get(PROCESSES_ENV)) or sys.platform == "win32"


def snapshot(env: Mapping[str, str], names: Sequence[str] | None = None) -> list[Proc]:
    """Every process this user can read (others are listed without image and command line);
    with ``names``, only those whose executable file name is one of them (case-insensitive):
    reading every process's command line takes about a second."""
    wanted = {n.lower() for n in names} if names is not None else None
    standin = env.get(PROCESSES_ENV)
    if standin:
        found = _read_standin(Path(standin))
        if wanted is None:
            return found
        return [p for p in found if p.image and _basename(p.image) in wanted]
    if sys.platform == "win32":
        return _windows_snapshot(wanted)
    return []


def _basename(image: str) -> str:
    return image.replace("\\", "/").rsplit("/", 1)[-1].lower()


def alive(env: Mapping[str, str], pids: Sequence[int]) -> list[int]:
    """Those of ``pids`` still running."""
    standin = env.get(PROCESSES_ENV)
    if standin:
        known = {p.pid for p in _read_standin(Path(standin))}
        return [p for p in pids if p in known]
    if sys.platform == "win32":
        return [p for p in pids if _windows_alive(p)]
    return []


def wait_exit(env: Mapping[str, str], pids: Sequence[int], timeout: float) -> bool:
    """Wait at most ``timeout`` seconds for all of ``pids`` to exit; whether they all did."""
    deadline = time.monotonic() + timeout
    standin = env.get(PROCESSES_ENV)
    if standin or sys.platform != "win32":
        while alive(env, pids):
            if time.monotonic() >= deadline:
                return False
            time.sleep(_STANDIN_POLL_SECONDS)
        return True
    for pid in pids:
        left = max(0.0, deadline - time.monotonic())
        if not _windows_wait(pid, left):
            return False
    return True


def _read_standin(path: Path) -> list[Proc]:
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    table = cast("dict[str, Any]", data) if isinstance(data, dict) else {}
    rows = cast("list[Any]", table.get("processes") or [])
    found: list[Proc] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        item = cast("dict[str, Any]", row)
        started = item.get("started")
        found.append(
            Proc(
                pid=int(item.get("pid") or 0),
                image=item.get("image"),
                command=item.get("command"),
                started=float(started) if isinstance(started, (int, float)) else None,
            )
        )
    return found


# ---------------------------------------------------------------------- Windows

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")

    _TH32CS_SNAPPROCESS = 0x2
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _SYNCHRONIZE = 0x00100000
    _WAIT_OBJECT_0 = 0
    _STILL_ACTIVE = 259
    _ProcessCommandLineInformation = 60
    _INVALID_HANDLE = ctypes.c_void_p(-1).value
    # FILETIME counts 100 ns intervals since 1601-01-01.
    _EPOCH_DIFFERENCE = 11644473600

    class _ProcessEntry(ctypes.Structure):
        _fields_ = (
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        )

    class _UnicodeString(ctypes.Structure):
        _fields_ = (
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", ctypes.c_void_p),
        )

    _CreateToolhelp32Snapshot = _kernel32.CreateToolhelp32Snapshot
    _CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _Process32FirstW = _kernel32.Process32FirstW
    _Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    _Process32FirstW.restype = wintypes.BOOL
    _Process32NextW = _kernel32.Process32NextW
    _Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    _Process32NextW.restype = wintypes.BOOL
    _OpenProcess = _kernel32.OpenProcess
    _OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _OpenProcess.restype = wintypes.HANDLE
    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = (wintypes.HANDLE,)
    _CloseHandle.restype = wintypes.BOOL
    _QueryFullProcessImageNameW = _kernel32.QueryFullProcessImageNameW
    _QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    _QueryFullProcessImageNameW.restype = wintypes.BOOL
    _GetProcessTimes = _kernel32.GetProcessTimes
    _GetProcessTimes.argtypes = (
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    )
    _GetProcessTimes.restype = wintypes.BOOL
    _GetExitCodeProcess = _kernel32.GetExitCodeProcess
    _GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _GetExitCodeProcess.restype = wintypes.BOOL
    _WaitForSingleObject = _kernel32.WaitForSingleObject
    _WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _WaitForSingleObject.restype = wintypes.DWORD
    _NtQueryInformationProcess = _ntdll.NtQueryInformationProcess
    _NtQueryInformationProcess.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    )
    _NtQueryInformationProcess.restype = ctypes.c_long

    def _image(handle: int) -> str | None:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not _QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value

    def _command(handle: int) -> str | None:
        needed = wintypes.ULONG(0)
        _NtQueryInformationProcess(
            handle, _ProcessCommandLineInformation, None, 0, ctypes.byref(needed)
        )
        if not needed.value:
            return None
        buffer = ctypes.create_string_buffer(needed.value)
        status = _NtQueryInformationProcess(
            handle, _ProcessCommandLineInformation, buffer, needed.value, ctypes.byref(needed)
        )
        if status < 0:
            return None
        text = _UnicodeString.from_buffer(buffer)
        if not text.Buffer or not text.Length:
            return ""
        return ctypes.wstring_at(text.Buffer, text.Length // 2)

    def _started(handle: int) -> float | None:
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not _GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            return None
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        return ticks / 10_000_000 - _EPOCH_DIFFERENCE

    def _windows_snapshot(wanted: set[str] | None) -> list[Proc]:
        snap = _CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snap or snap == _INVALID_HANDLE:
            return []
        pids: list[tuple[int, str]] = []
        try:
            entry = _ProcessEntry()
            entry.dwSize = ctypes.sizeof(_ProcessEntry)
            ok = _Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                pids.append((int(entry.th32ProcessID), str(entry.szExeFile)))
                ok = _Process32NextW(snap, ctypes.byref(entry))
        finally:
            _CloseHandle(snap)
        found: list[Proc] = []
        for pid, name in pids:
            if pid == 0 or (wanted is not None and name.lower() not in wanted):
                continue
            handle = _OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                found.append(Proc(pid=pid, image=None, command=None, started=None))
                continue
            try:
                found.append(
                    Proc(
                        pid=pid,
                        image=_image(handle) or name,
                        command=_command(handle),
                        started=_started(handle),
                    )
                )
            finally:
                _CloseHandle(handle)
        return found

    def _windows_alive(pid: int) -> bool:
        handle = _OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD(0)
            if not _GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE
        finally:
            _CloseHandle(handle)

    def _windows_wait(pid: int, timeout: float) -> bool:
        handle = _OpenProcess(_SYNCHRONIZE, False, pid)
        if not handle:
            return True  # gone already (or never ours)
        try:
            millis = max(0, min(int(timeout * 1000), 0x7FFFFFFE))
            return _WaitForSingleObject(handle, millis) == _WAIT_OBJECT_0
        finally:
            _CloseHandle(handle)

else:

    def _windows_snapshot(wanted: set[str] | None) -> list[Proc]:
        return []

    def _windows_alive(pid: int) -> bool:
        return False

    def _windows_wait(pid: int, timeout: float) -> bool:
        return True
