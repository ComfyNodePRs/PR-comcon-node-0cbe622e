"""Open ComfyUI on the
worker without taking the user away from the Comcon dashboard.

The graph editor needs a ComfyUI browser page on the worker (comcon_sync.js
runs inside it). When there is none, Comcon relays `open-comfy-tab` and the
node shows its OWN local ComfyUI URL in a NEW WINDOW of the default browser,
then gives focus back to the window that was in front (core/window_focus; the
window-system work runs in a short-lived helper process, core/focus_helper).
Leaving focus on the new window would let a user at the worker mistake it for
the editor.

What this does NOT do: launch, stop or relaunch ComfyUI. Only a browser
window is opened.

Honest outcomes (never an exception to the caller):
  {"opened": True, "url": ..., "focus_kept": bool, "reason": ...}  -- focus_kept
        is True only when the new window was SEEN (window-list diff) and focus
        ended on the prior window: focus_restored / new_window_minimized /
        new_window_in_background / opened_in_background (macOS Chromium).
        False otherwise: no_new_window (the browser opened a tab, or a cold
        start > 5 s) / browser_may_open_a_tab / focus_moved_elsewhere (the user
        switched: left alone) / wayland_no_focus_control / restore_failed /
        active_window_unknown / no_focus_control / focus_helper_failed /
        focus_unknown / timeout
  {"opened": False, "reason": "rate_limited", "retry_after": s}  -- one open per
        OPEN_TAB_MIN_INTERVAL_S per node process, attempts included
  {"opened": False, "reason": "no_display"}  -- Linux process with no X/Wayland
        session (headless/service start): nothing could be shown
  {"opened": False, "reason": "no_browser"}  -- the OS had no browser to run
"""
from __future__ import annotations

import hmac
import logging
import os
import shutil
import sys
import threading
import time
import webbrowser
from typing import Callable, Mapping

from . import state
from .utils import get_comfyui_port

diag = logging.getLogger("comcon_node")

OPEN_TAB_MIN_INTERVAL_S = 30.0

_lock = threading.Lock()
_last_open_at: float | None = None


def _reset_for_tests() -> None:
    global _last_open_at
    with _lock:
        _last_open_at = None


def local_comfyui_url() -> str:
    """The node's own ComfyUI URL -- the port SSOT, loopback only."""
    return f"http://127.0.0.1:{get_comfyui_port()}/"


def has_display(env: Mapping[str, str], platform: str) -> bool:
    """Linux needs an X or Wayland session to show anything. Windows/macOS: a
    process in the user's session can; `webbrowser` reports if it cannot."""
    if platform.startswith("linux"):
        return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))
    return True


def is_tunnel_origin(headers: Mapping[str, str]) -> bool:
    """True only for a request made by the node's own tunnel dispatcher.

    Compared as UTF-8 bytes: hmac.compare_digest raises TypeError on a
    non-ASCII str, which would turn a forged header into a 500."""
    got = ""
    for k, v in headers.items():
        if isinstance(k, str) and k.lower() == state.TUNNEL_ORIGIN_HEADER.lower():
            got = v if isinstance(v, str) else ""
            break
    if not got:
        return False
    return hmac.compare_digest(got.encode("utf-8", "surrogateescape"),
                               state.TUNNEL_ORIGIN_SECRET.encode("ascii"))


# `webbrowser.open` runs whatever browser the OS/BROWSER env names.
# A console browser (BROWSER=lynx) would take over and block the calling thread
# indefinitely. Only a browser that returns immediately (a GUI or background
# launcher) is used, and the call runs on a daemon thread with a deadline.
OPEN_URL_TIMEOUT_S = 10.0


# Refuse ONLY known text browsers. A GenericBrowser is
# also what a custom BROWSER command, wslview or BROWSER=firefox become, and
# those are real GUI browsers.
_TEXT_BROWSERS = frozenset({"lynx", "w3m", "links", "links2", "elinks", "netrik", "browsh", "carbonyl"})


def _browser_basename(cmd: str) -> str:
    """The real executable name behind `cmd` (www-browser / x-www-browser are
    Debian alternatives symlinks: judge what they point to)."""
    path = shutil.which(cmd) or cmd
    try:
        path = os.path.realpath(path)
    except OSError:
        pass
    return os.path.basename(path).lower()


def _is_console_browser(browser: object) -> bool:
    name = getattr(browser, "name", "") or ""
    if not isinstance(name, str) or not name:
        return False
    return _browser_basename(name.split()[0]) in _TEXT_BROWSERS or \
        os.path.basename(name.split()[0]).lower() in _TEXT_BROWSERS


def open_url_in_gui_browser(url: str, new: int = 2) -> bool:
    """Show `url` in the worker's GUI browser. False if there is none, it is a
    console browser, it failed, or it did not return within OPEN_URL_TIMEOUT_S.
    The ONE way the node opens a browser (open-comfy-tab, open-dashboard)."""
    try:
        browser = webbrowser.get()
    except webbrowser.Error:
        diag.warning("[Comcon] no runnable browser on this worker")
        return False
    if _is_console_browser(browser):
        diag.warning("[Comcon] refusing console browser %r: it would block the node", getattr(browser, "name", browser))
        return False
    result: dict = {}

    def _run():
        try:
            result["ok"] = bool(browser.open(url, new=new))
        except Exception:
            diag.exception("[Comcon] browser failed to open a URL")
            result["ok"] = False

    t = threading.Thread(target=_run, name="comcon-open-url", daemon=True)
    t.start()
    t.join(OPEN_URL_TIMEOUT_S)
    if t.is_alive():
        diag.warning("[Comcon] browser did not return within %.0f s; not waiting", OPEN_URL_TIMEOUT_S)
        return False
    return result.get("ok", False)


def open_comfy_tab(
    *,
    opener: Callable[..., bool] | None = None,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    now: Callable[[], float] = time.time,
    window_opener: Callable[..., dict] | None = None,
) -> dict:
    global _last_open_at
    from . import window_focus
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    opener = open_url_in_gui_browser if opener is None else opener
    window_opener = window_focus.open_in_new_window_keep_focus if window_opener is None else window_opener
    with _lock:
        t = now()
        if _last_open_at is not None and t - _last_open_at < OPEN_TAB_MIN_INTERVAL_S:
            return {"opened": False, "reason": "rate_limited",
                    "retry_after": round(OPEN_TAB_MIN_INTERVAL_S - (t - _last_open_at), 1)}
        if not has_display(env, platform):
            diag.warning("[Comcon] open-comfy-tab: no display session; cannot show ComfyUI")
            return {"opened": False, "reason": "no_display"}
        _last_open_at = t
    url = local_comfyui_url()
    try:
        res = window_opener(url, opener=opener, env=env, platform=platform)
    except Exception:
        diag.exception("[Comcon] open-comfy-tab: the browser could not be started")
        return {"opened": False, "reason": "no_browser"}
    if not isinstance(res, dict) or not res.get("launched"):
        diag.warning("[Comcon] open-comfy-tab: no runnable browser for %s", url)
        return {"opened": False, "reason": "no_browser"}
    focus_kept = res.get("focus_kept") is True
    reason = res.get("reason") if isinstance(res.get("reason"), str) else None
    diag.info("[Comcon] open-comfy-tab: opened %s in a new browser window (focus kept: %s, %s)",
                url, focus_kept, reason)
    return {"opened": True, "url": url, "focus_kept": focus_kept, "reason": reason}
