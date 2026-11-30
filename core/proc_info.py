# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""
In-process facts about the ComfyUI process, read WITHOUT spawning anything.

comcon-node's import must not spawn a subprocess (``wmic`` can stall on a freshly
booted Windows box and is removed on current Windows 11 builds). The parent name
is read with the Toolhelp32 snapshot API via ctypes (microseconds, no child
process); POSIX uses ``/proc`` or a bounded ``ps``.

``process_age_s`` lets the node log how long ComfyUI had ALREADY been starting
before comcon-node was even imported, so a slow start can be attributed honestly.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Optional

__all__ = ["parent_process_name", "process_age_s", "pid_definitely_alive",
           "pid_start_time", "record_pid_identity", "record_identity",
           "linux_boot_id", "linux_start_ticks", "RECORD_START_SLACK_S"]


def _win_parent_name(ppid: int) -> Optional[str]:
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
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
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # F4: full signatures, HANDLE as c_void_p, so 64-bit handles never truncate.
    _pe = ctypes.POINTER(PROCESSENTRY32W)
    k32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k32.Process32FirstW.argtypes = (ctypes.c_void_p, _pe)
    k32.Process32FirstW.restype = wintypes.BOOL
    k32.Process32NextW.argtypes = (ctypes.c_void_p, _pe)
    k32.Process32NextW.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = (ctypes.c_void_p,)
    k32.CloseHandle.restype = wintypes.BOOL
    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    _invalid = ctypes.c_void_p(-1).value
    if not snap or snap == _invalid:
        return None
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.th32ProcessID == ppid:
                return entry.szExeFile
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return None


def parent_process_name(ppid: Optional[int] = None) -> str:
    """Executable/command name of the parent process, or "" if unknown. Never raises."""
    ppid = os.getppid() if ppid is None else ppid
    try:
        if os.name == "nt":
            return _win_parent_name(int(ppid)) or ""
        comm = f"/proc/{int(ppid)}/comm"
        if os.path.exists(comm):
            with open(comm, "r", encoding="utf-8", errors="replace") as f:
                return f.read().strip()
        import subprocess  # macOS: no /proc
        res = subprocess.run(["ps", "-p", str(int(ppid)), "-o", "comm="],
                             capture_output=True, text=True, timeout=2)
        return res.stdout.strip()
    except Exception:
        return ""


def process_age_s() -> Optional[float]:
    """Seconds since THIS process was created, or None if unavailable."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.GetCurrentProcess.argtypes = ()
            _pft = ctypes.POINTER(wintypes.FILETIME)
            k32.GetProcessTimes.argtypes = (ctypes.c_void_p, _pft, _pft, _pft, _pft)
            k32.GetProcessTimes.restype = wintypes.BOOL
            c, e, kt, ut = (wintypes.FILETIME() for _ in range(4))
            if not k32.GetProcessTimes(k32.GetCurrentProcess(), ctypes.byref(c),
                                       ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
                return None
            ft = (int(c.dwHighDateTime) << 32) | int(c.dwLowDateTime)
            created = (ft - 116444736000000000) / 1e7  # FILETIME 1601 -> Unix epoch
            return max(0.0, time.time() - created)
        if sys.platform.startswith("linux"):
            with open("/proc/self/stat", "r") as f:
                fields = f.read().rsplit(")", 1)[1].split()
            start_ticks = int(fields[19])  # field 22 overall (starttime)
            with open("/proc/uptime", "r") as f:
                uptime = float(f.read().split()[0])
            return max(0.0, uptime - start_ticks / os.sysconf("SC_CLK_TCK"))
    except Exception:
        return None
    return None


def pid_definitely_alive(pid) -> bool:
    """True ONLY on positive proof that `pid` is a live process (never raises).

    Deliberately the OPPOSITE fail direction to __init__._supervisor_pid_alive
    (which fails SAFE to "alive" so a process we merely failed to inspect is
    never reaped). This one gates "another ComfyUI owns this data dir, so do not
    record a stop" -- and a wrong "alive" there would leave the marker "running"
    after a USER stop, i.e. autostart ComfyUI the user turned off (when unsure,
    never autostart). So any doubt answers False.
    Windows: OpenProcess + GetExitCodeProcess == STILL_ACTIVE, or
    ERROR_ACCESS_DENIED (the kernel found it). POSIX: kill(pid, 0) succeeds or
    EPERM (it exists)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            k32.OpenProcess.restype = ctypes.c_void_p
            k32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD))
            k32.GetExitCodeProcess.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = (ctypes.c_void_p,)
            k32.CloseHandle.restype = wintypes.BOOL
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return ctypes.get_last_error() == 5  # ACCESS_DENIED: exists
            try:
                code = wintypes.DWORD()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# pid-reuse: does a live pid still belong to the record that names it?
# ---------------------------------------------------------------------------

RECORD_START_SLACK_S = 2.0


def pid_start_time(pid) -> Optional[float]:
    """Creation time of `pid` as epoch seconds, or None if it cannot be read.
    Windows GetProcessTimes; Linux /proc/<pid>/stat starttime + /proc/stat btime;
    macOS `ps -o lstart=` (1 s resolution). Never raises."""
    try:
        pid = int(pid)
        if pid <= 0:
            return None
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            k32.OpenProcess.restype = ctypes.c_void_p
            _pft = ctypes.POINTER(wintypes.FILETIME)
            k32.GetProcessTimes.argtypes = (ctypes.c_void_p, _pft, _pft, _pft, _pft)
            k32.GetProcessTimes.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = (ctypes.c_void_p,)
            k32.CloseHandle.restype = wintypes.BOOL
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return None
            try:
                c, e, kt, ut = (wintypes.FILETIME() for _ in range(4))
                if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e),
                                           ctypes.byref(kt), ctypes.byref(ut)):
                    return None
                ft = (int(c.dwHighDateTime) << 32) | int(c.dwLowDateTime)
                return (ft - 116444736000000000) / 1e7
            finally:
                k32.CloseHandle(h)
        if sys.platform.startswith("linux"):
            with open("/proc/%d/stat" % pid, "r") as f:
                ticks = float(f.read().rsplit(")", 1)[1].split()[19])
            btime = None
            with open("/proc/stat", "r") as f:
                for line in f:
                    if line.startswith("btime "):
                        btime = float(line.split()[1])
                        break
            if btime is None:
                return None
            return btime + ticks / os.sysconf("SC_CLK_TCK")
        if sys.platform == "darwin":
            # TZ=UTC + timegm: no dependence on the local zone or a DST edge.
            import calendar
            import subprocess
            out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)],
                                 capture_output=True, text=True, timeout=5,
                                 env={"LC_ALL": "C", "TZ": "UTC",
                                      "PATH": "/bin:/usr/bin"}).stdout.strip()
            if not out:
                return None
            return float(calendar.timegm(time.strptime(" ".join(out.split()),
                                                       "%a %b %d %H:%M:%S %Y")))
    except Exception:
        return None
    return None


def linux_boot_id() -> Optional[str]:
    """This boot's id (Linux), or None elsewhere / on failure."""
    try:
        if not sys.platform.startswith("linux"):
            return None
        with open("/proc/sys/kernel/random/boot_id", "r") as f:
            return f.read().strip() or None
    except Exception:
        return None


def linux_start_ticks(pid) -> Optional[int]:
    """Raw /proc/<pid>/stat starttime (clock ticks since boot), or None. Unlike
    a wall-clock start time it cannot move when the system clock is stepped."""
    try:
        if not sys.platform.startswith("linux"):
            return None
        with open("/proc/%d/stat" % int(pid), "r") as f:
            return int(f.read().rsplit(")", 1)[1].split()[19])
    except Exception:
        return None


def record_identity(pid, record, **kw) -> str:
    """record_pid_identity fed from a supervisor record dict."""
    record = record if isinstance(record, dict) else {}
    return record_pid_identity(pid, record.get("launched_at"),
                               boot_id=record.get("boot_id"),
                               start_ticks=record.get("start_ticks"), **kw)


def record_pid_identity(pid, launched_at, start_time_fn=None, *, boot_id=None,
                        start_ticks=None, boot_id_fn=None, ticks_fn=None) -> str:
    """Is the live `pid` the process a supervisor record describes?

    "match"   -- it started no later than the record's launched_at (+slack).
    "reused"  -- it started AFTER the record was written: the recorded process
                 died and the OS handed its pid to something else.
    "unknown" -- launched_at missing/garbled or the start time unreadable.

    ONE-SIDED on purpose: the node writes launched_at at custom-node import,
    which on a cold boot is minutes after the process started (minutes in the
    torch import), so a symmetric window would call the genuine owner stale. A
    reused pid can only have been created after its predecessor wrote the
    record, so `start > launched_at + slack` is exactly the reuse signature.

    Linux, when the record carries boot_id + start_ticks (written by the node
    itself): compared EXACTLY and immune to clock steps -- another boot means
    the recorded process is gone whatever pid is alive now; same boot, the pid
    is that process only if its starttime ticks are identical. The wall-clock
    compare is the fallback when either side is unavailable."""
    try:
        if boot_id and isinstance(start_ticks, int) and not isinstance(start_ticks, bool):
            cur_boot = (boot_id_fn or linux_boot_id)()
            ticks = (ticks_fn or linux_start_ticks)(pid)
            if cur_boot and ticks is not None:
                if cur_boot != boot_id:
                    return "reused"
                return "match" if ticks == start_ticks else "reused"
        if isinstance(launched_at, bool) or not isinstance(launched_at, (int, float)):
            return "unknown"
        start = (start_time_fn or pid_start_time)(pid)
        if start is None:
            return "unknown"
        return "reused" if start > float(launched_at) + RECORD_START_SLACK_S else "match"
    except Exception:
        return "unknown"
