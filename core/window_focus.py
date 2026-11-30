"""Open a URL in a NEW browser window and keep focus
where it was (the Comcon dashboard).

  1. snapshot   the window in front + every top-level window that exists
  2. launch     the default browser with its own "new window" flag (on a
                thread: the launcher may return seconds after the window shows)
  3. watch      (alongside 2) the ONE window that did not exist in (1) is the new window;
                only if IT took focus is focus given back to the window from
                (1) (or, if refused, THAT window is minimized). Nothing is
                matched by title.

(1) and (3) run in core/focus_helper.py as a short-lived CHILD PROCESS with a
hard timeout: Xlib's default error handler calls exit(1), and
a hung window can block a Win32 call; either now costs only the helper, never
ComfyUI or a node thread. One overall deadline (OVERALL_DEADLINE_S) bounds the
whole thing, well under the backend relay's 15 s.

focus_kept is True only when the helper SAW the new window and focus ended on
the prior window. Everything else is False with a reason:
  Linux X11     webbrowser new=1 (Chrome/Firefox: --new-window). If the browser
                opened a tab instead (xdg-open, an unknown browser, a cold start
                slower than FOCUS_WAIT_S) no new window appears -> no_new_window.
  Linux Wayland (WAYLAND_DISPLAY set, XWayland included) a client cannot read
                or set focus -> wayland_no_focus_control.
  Windows       the default browser's exe from the registry with its new-window
                flag; a browser not in _NEW_WINDOW_FLAG falls back to the OS
                opener (may be a tab) -> browser_may_open_a_tab.
  macOS         a Chromium default browser: `open -g -n -b <id> --args
                --new-window <url>` (background, new window); any other browser
                `open -g <url>` may add a tab -> browser_may_open_a_tab.

Browser process only: nothing here launches or relaunches ComfyUI.
Answer: {"launched": bool, "focus_kept": bool, "reason": str}.
"""
from __future__ import annotations

import json
import logging
import os
import plistlib
import subprocess
import sys
import threading
import time
from typing import Callable, Mapping

diag = logging.getLogger("comcon_node")

OVERALL_DEADLINE_S = 10.0   # the whole open + give-back; the backend waits 15 s
SNAPSHOT_TIMEOUT_S = 2.0
LAUNCH_TIMEOUT_S = 6.0      # a launcher with no watch (Wayland, macOS, fallbacks)
QUICK_FAIL_S = 0.3          # a launcher that fails at once: no browser, skip the watch
FOCUS_WAIT_S = 5.0          # how long the new window has to appear
HELPER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "focus_helper.py")
_CREATE_NO_WINDOW = 0x08000000


def session_kind(env: Mapping[str, str], platform: str) -> str:
    """'windows' | 'mac' | 'x11' | 'wayland' | 'none'. WAYLAND_DISPLAY wins over
    DISPLAY: under XWayland the X server cannot see or move native windows."""
    if platform.startswith("win"):
        return "windows"
    if platform == "darwin":
        return "mac"
    if env.get("WAYLAND_DISPLAY") or env.get("XDG_SESSION_TYPE", "").lower() == "wayland":
        return "wayland"
    return "x11" if env.get("DISPLAY") else "none"


# ---------------------------------------------------------------------------
# the helper process
# ---------------------------------------------------------------------------

def run_helper(cmd: str, args: dict, *, timeout: float, helper_path: str | None = None,
               executable: str | None = None, platform: str | None = None, run=subprocess.run) -> dict | None:
    """Run focus_helper.py once. None when it failed, died (an Xlib exit) or
    did not answer within `timeout` (subprocess.run kills it)."""
    platform = sys.platform if platform is None else platform
    argv = [executable or sys.executable, "-I", helper_path or HELPER_PATH, cmd, json.dumps(args)]
    kw = {"creationflags": _CREATE_NO_WINDOW} if platform.startswith("win") else {}
    try:
        r = run(argv, capture_output=True, text=True, timeout=max(0.1, timeout),
                stdin=subprocess.DEVNULL, **kw)
    except subprocess.TimeoutExpired:
        diag.warning("[Comcon] focus helper (%s) did not answer within %.1f s; stopped it", cmd, timeout)
        return None
    except Exception:
        diag.exception("[Comcon] focus helper (%s) could not run", cmd)
        return None
    out = None
    for line in reversed((r.stdout or "").strip().splitlines()):
        try:
            out = json.loads(line)
            break
        except ValueError:
            continue
    if r.returncode != 0 or not isinstance(out, dict) or "error" in out:
        diag.warning("[Comcon] focus helper (%s) failed: exit %s, %s", cmd, r.returncode,
                       (out or {}).get("error") if isinstance(out, dict) else "no answer")
        return None
    return out


class _Launch:
    """fn() on a daemon thread. The browser launcher may take seconds to
    return (Python's webbrowser waits up to 5 s for Chrome's remote call)
    while the new window is already on screen, so the watch runs alongside."""

    def __init__(self, fn: Callable[[], bool]):
        self._res: dict = {}

        def _go():
            try:
                self._res["ok"] = bool(fn())
            except Exception:
                diag.exception("[Comcon] starting the browser failed")
                self._res["ok"] = False
        self._t = threading.Thread(target=_go, name="comcon-open-window", daemon=True)
        self._t.start()

    def result(self, timeout: float) -> bool | None:
        """True / False once the launcher returned, None while it is still running."""
        self._t.join(max(0.0, timeout))
        return None if self._t.is_alive() else self._res.get("ok", False)


def _bounded(fn: Callable[[], bool], timeout: float) -> bool:
    return _Launch(fn).result(timeout) is True


def _keep_focus(kind: str, display: str, launch: Callable[[], bool], *, helper, clock) -> dict:
    deadline = clock() + OVERALL_DEADLINE_S

    def left() -> float:
        return deadline - clock()
    base = {"kind": kind, "display": display}
    snap = helper("snapshot", base, timeout=min(SNAPSHOT_TIMEOUT_S, left()))
    job = _Launch(launch)
    early = job.result(QUICK_FAIL_S)
    if early is False:
        return {"launched": False, "focus_kept": False, "reason": "no_browser"}
    prev = (snap or {}).get("active")
    budget = left() - 0.5  # the helper answers before the parent's hard stop
    res = None
    if prev and budget > 0:
        res = helper("watch", {**base, "prev": prev, "before": snap.get("windows") or [],
                               "wait_s": min(FOCUS_WAIT_S, budget), "budget_s": budget},
                     timeout=max(0.1, left()))
    seen = bool(res and res.get("new_window"))
    # a window on screen already says the launch worked: do not wait for the launcher
    launched = early if early is not None else job.result(0.0 if seen else max(0.0, left()))
    if launched is None:  # the launcher is still running
        launched = seen
    if not launched:
        return {"launched": False, "focus_kept": False, "reason": "no_browser"}
    if not snap:
        return {"launched": True, "focus_kept": False, "reason": "no_focus_control"}
    if not prev:
        return {"launched": True, "focus_kept": False, "reason": "active_window_unknown"}
    if budget <= 0:
        return {"launched": True, "focus_kept": False, "reason": "timeout"}
    if not res:
        return {"launched": True, "focus_kept": False, "reason": "focus_helper_failed"}
    reason = res.get("reason") if isinstance(res.get("reason"), str) else "focus_unknown"
    return {"launched": True, "focus_kept": res.get("focus_kept") is True, "reason": reason}


# ---------------------------------------------------------------------------
# Windows: the default browser and its new-window flag
# ---------------------------------------------------------------------------

# exe basename -> its "open in a new window" flag
_NEW_WINDOW_FLAG = {"chrome.exe": "--new-window", "msedge.exe": "--new-window", "brave.exe": "--new-window",
                    "vivaldi.exe": "--new-window", "opera.exe": "--new-window", "chromium.exe": "--new-window",
                    "firefox.exe": "-new-window", "librewolf.exe": "-new-window", "waterfox.exe": "-new-window"}


def windows_default_browser_exe(winreg=None) -> str | None:
    """The default http browser's exe (HKCU UserChoice ProgId -> open command)."""
    try:
        if winreg is None:
            import winreg  # type: ignore[no-redef]
        key = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            progid = winreg.QueryValueEx(k, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{progid}\shell\open\command") as k:
            cmd = winreg.QueryValueEx(k, "")[0]
    except Exception:
        return None
    cmd = (cmd or "").strip()
    if cmd.startswith('"'):
        return cmd[1:].split('"', 1)[0] or None
    return cmd.split(" ", 1)[0] or None


def windows_new_window_argv(url: str, winreg=None) -> list[str] | None:
    exe = windows_default_browser_exe(winreg)
    if not exe:
        return None
    flag = _NEW_WINDOW_FLAG.get(exe.replace("\\", "/").rsplit("/", 1)[-1].lower())
    return [exe, flag, url] if flag else None


# ---------------------------------------------------------------------------
# macOS: the default browser's bundle id (Chromium ones take --new-window)
# ---------------------------------------------------------------------------

_MAC_CHROMIUM = frozenset({"com.google.chrome", "com.google.chrome.beta", "com.google.chrome.canary",
                           "com.microsoft.edgemac", "com.brave.browser", "com.vivaldi.vivaldi",
                           "org.chromium.chromium", "com.operasoftware.opera"})
_MAC_LS_PLIST = "~/Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"


def mac_default_browser_bundle(path: str = _MAC_LS_PLIST) -> str | None:
    try:
        with open(os.path.expanduser(path), "rb") as f:
            handlers = plistlib.load(f).get("LSHandlers") or []
    except Exception:
        return None
    for h in handlers:
        if isinstance(h, dict) and h.get("LSHandlerURLScheme") in ("http", "https"):
            bid = h.get("LSHandlerRoleAll")
            if isinstance(bid, str) and bid:
                return bid.lower()
    return None


def _open_mac(url: str, *, run, mac_browser) -> dict:
    bundle = mac_browser()
    if bundle in _MAC_CHROMIUM:
        argv, kept, reason = ["open", "-g", "-n", "-b", bundle, "--args", "--new-window", url], True, "opened_in_background"
    else:
        argv, kept, reason = ["open", "-g", url], False, "browser_may_open_a_tab"
    try:
        ok = run(argv, capture_output=True, timeout=LAUNCH_TIMEOUT_S).returncode == 0
    except Exception:
        ok = False
    return {"launched": ok, "focus_kept": ok and kept, "reason": reason if ok else "no_browser"}


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def open_in_new_window_keep_focus(
    url: str,
    *,
    opener: Callable[..., bool],
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    helper: Callable[..., dict | None] | None = None,
    winreg=None,
    mac_browser: Callable[[], str | None] = mac_default_browser_bundle,
    run=subprocess.run,
    popen=subprocess.Popen,
    clock=time.monotonic,
) -> dict:
    """Open `url` in a new window of the default browser and keep the window
    that was in front in front. Never raises."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    kind = session_kind(env, platform)
    helper = run_helper if helper is None else helper

    def _webbrowser_new_window() -> bool:
        return bool(opener(url, new=1))

    try:
        if kind == "mac":
            return _open_mac(url, run=run, mac_browser=mac_browser)
        if kind in ("wayland", "none"):
            ok = _bounded(_webbrowser_new_window, LAUNCH_TIMEOUT_S)
            why = "wayland_no_focus_control" if kind == "wayland" else "no_focus_control"
            return {"launched": ok, "focus_kept": False, "reason": why if ok else "no_browser"}
        if kind == "windows":
            argv = windows_new_window_argv(url, winreg)
            if not argv:
                ok = _bounded(_webbrowser_new_window, LAUNCH_TIMEOUT_S)
                return {"launched": ok, "focus_kept": False, "reason": "browser_may_open_a_tab" if ok else "no_browser"}

            def _launch() -> bool:
                popen(argv, close_fds=True, creationflags=0x00000008 | 0x00000200)  # DETACHED | NEW_GROUP
                return True
            return _keep_focus("windows", "", _launch, helper=helper, clock=clock)
        return _keep_focus("x11", env.get("DISPLAY", ""), _webbrowser_new_window, helper=helper, clock=clock)
    except Exception:
        diag.exception("[Comcon] open-comfy-tab: opening the browser window failed")
        return {"launched": False, "focus_kept": False, "reason": "no_browser"}
