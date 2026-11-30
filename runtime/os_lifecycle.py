# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""Is the OS (or the user's session) going down right now? Stdlib-only.

The ONE authority
for that question, consumed by:
  - supervisor.py      -- never relaunch ComfyUI into a dying OS;
  - core.supervisor_link.classify_termination -- a SIGTERM during shutdown or
    logout is NOT a user stop, so the desired-run-state marker stays "running"
    and ComfyUI comes back after the reboot; any other SIGTERM (the user's
    `kill`, a launcher quitting) IS a user stop.

Stdlib-only and standalone on purpose: supervisor.py loads it by path from its
own directory and cannot import the comcon_node package.

FAIL DIRECTIONS (read before changing):
  - os_shutting_down(): probe failure -> False. The supervisor then relaunches as
    it always did -- never suppress crash recovery on a guess.
  - session_or_os_ending(): probe failure -> None ("not ending"), so the SIGTERM
    is recorded as a USER STOP and the marker goes "stopped". That is the
    fail-closed rule: when unsure whether the user turned ComfyUI off,
    never start it on boot.
"""
from __future__ import annotations

import os
import subprocess
import sys

PROBE_TIMEOUT_S = 1.5

_baseline = {"graphical_active": None}


def _run_probe(argv):
    """Run a short status command; return stripped stdout or None. Never raises."""
    try:
        out = subprocess.run(
            argv, capture_output=True, text=True,
            timeout=PROBE_TIMEOUT_S, check=False,
        )
        return (out.stdout or "").strip()
    except Exception:
        return None


def os_shutting_down() -> bool:
    """True when the operating system is shutting down / rebooting.

    Linux (systemd): `systemctl is-system-running` reports "stopping" once the
    shutdown transaction is queued; logind's PreparingForShutdown flips True the
    moment a reboot/poweroff is requested. Windows: GetSystemMetrics
    (SM_SHUTTINGDOWN). Anything else -> False.
    """
    try:
        if os.name == "nt":
            import ctypes  # stdlib
            SM_SHUTTINGDOWN = 0x2000
            return bool(ctypes.windll.user32.GetSystemMetrics(SM_SHUTTINGDOWN))
        if sys.platform.startswith("linux"):
            if _run_probe(["systemctl", "is-system-running"]) == "stopping":
                return True
            if _run_probe([
                "busctl", "get-property", "org.freedesktop.login1",
                "/org/freedesktop/login1", "org.freedesktop.login1.Manager",
                "PreparingForShutdown",
            ]) == "b true":
                return True
    except Exception:
        return False
    return False


def teardown_in_progress():
    """Return "os_shutdown", "logout", or None -- TRANSIENT teardown states only.

    The supervisor's pre-relaunch check.
    Only states that exist while the teardown is actually running qualify, so a
    probe can never latch a false "ending" and disable crash recovery for good:
      - the OS shutting down / rebooting (os_shutting_down; Windows'
        SM_SHUTTINGDOWN is also set during a LOGOFF of the current session);
      - Linux: the user's systemd manager "stopping" (logout, no linger);
      - Linux: graphical-session.target "deactivating" (GNOME/KDE logout).
    Deliberately NOT used here: logind session State=="closing" (persists for as
    long as a process lingers after logout under KillUserProcesses=no -- a
    supervisor started from ssh/nohup would never relaunch again) and
    /run/nologin (created minutes ahead by a scheduled `shutdown +N`, and by
    admins for maintenance). Probe failure -> None (relaunch as before).
    """
    if os_shutting_down():
        return "os_shutdown"
    if not sys.platform.startswith("linux"):
        return None
    try:
        if _run_probe(["systemctl", "--user", "is-system-running"]) == "stopping":
            return "logout"
        if _run_probe(["systemctl", "--user", "is-active",
                       "graphical-session.target"]) == "deactivating":
            return "logout"
    except Exception:
        return None
    return None


def capture_session_baseline() -> None:
    """Record, at ComfyUI startup, whether a graphical session target was
    active -- so a later "inactive" can be read as "the session ended" rather
    than "this was never a graphical session" (ssh / headless)."""
    if not sys.platform.startswith("linux"):
        return
    _baseline["graphical_active"] = (
        _run_probe(["systemctl", "--user", "is-active", "graphical-session.target"]) == "active"
    )


def session_or_os_ending():
    """Return "os_shutdown", "logout", or None.

    Linux: OS shutdown (above); the user's systemd manager stopping (logout with
    no linger); the graphical session target going away after it was active at
    startup; logind marking our session "closing". Windows: SM_SHUTTINGDOWN
    (logoff arrives as CTRL_LOGOFF_EVENT on the console handler instead).
    macOS: no reliable probe -> None (fail closed: recorded as a user stop).
    """
    ending = teardown_in_progress()
    if ending:
        return ending
    if not sys.platform.startswith("linux"):
        return None
    try:
        gst = _run_probe(["systemctl", "--user", "is-active", "graphical-session.target"])
        if gst == "inactive" and _baseline.get("graphical_active"):
            return "logout"
        sid = os.environ.get("XDG_SESSION_ID")
        if sid and _run_probe(["loginctl", "show-session", sid, "-p", "State", "--value"]) == "closing":
            return "logout"
    except Exception:
        return None
    return None
