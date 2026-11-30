"""What the user can see, and how old the supervisor
is, read at HELLO so a release line can quote it per worker. Display-only facts:
no paths, no names. Never raises."""
from __future__ import annotations

import json
import os
import sys

_LOCK = "comcon_autostart_view.lock"
_PID_FILE = "comcon_supervisor.pid"


def _windows_console_visible() -> bool:
    import ctypes
    hwnd = ctypes.windll.kernel32.GetConsoleWindow()
    return bool(hwnd) and bool(ctypes.windll.user32.IsWindowVisible(hwnd))


def _viewer_live(data_dir: str, alive) -> bool:
    try:
        with open(os.path.join(data_dir, _LOCK), encoding="utf-8") as fh:
            return bool(alive(int(json.load(fh).get("viewer_pid", -1))))
    except (OSError, ValueError, TypeError):
        return False


def _supervisor_started_at(data_dir: str):
    try:
        with open(os.path.join(data_dir, _PID_FILE), encoding="utf-8") as fh:
            fields = fh.read().split()
        return float(fields[1]) if len(fields) > 1 else None
    except (OSError, ValueError):
        return None


def console_surface(data_dir: str, *, alive, os_name=None, stdout=None, stdin=None, windows_visible=None) -> str:
    """"console": this process writes to a window the user can see. "viewer": the
    read-only viewer follows the log. "none": nothing visible, a state that is
    not acceptable; a matrix row reading it is not passed."""
    os_name = os_name or os.name
    try:
        if os_name == "nt":
            if (windows_visible or _windows_console_visible)():
                return "console"
        elif (stdout if stdout is not None else sys.stdout).isatty() or (stdin if stdin is not None else sys.stdin).isatty():
            # stdin too: 'start.sh 2>&1 | tee log' in a terminal pipes stdout, and a person sees it.
            return "console"
    except Exception:
        pass
    return "viewer" if _viewer_live(data_dir, alive) else "none"


def hello_field(data_dir: str, alive) -> dict:
    return {"surface": console_surface(data_dir, alive=alive),
            "supervisor_started_at": _supervisor_started_at(data_dir)}
