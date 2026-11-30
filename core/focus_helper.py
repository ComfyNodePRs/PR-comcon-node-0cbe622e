"""The short-lived child process that does ALL the
window-system work for core/window_focus.py.

Why a separate process: Xlib's default error handler calls exit(1), so a
BadWindow (a window that closed between two calls) inside the node's own
process would kill ComfyUI. Here every X11 / Win32 call runs
in `python -I focus_helper.py <cmd> <json>`, started by window_focus with a
hard timeout. If this process dies or hangs, only this process is lost; the
node reads "no answer" and reports focus_kept False.

Inside it is still careful: XSetErrorHandler / XSetIOErrorHandler are
installed before any request and XCloseDisplay is always called. On Windows
only non-blocking calls touch the NEW window (ShowWindowAsync); the restore
calls (BringWindowToTop / SetForegroundWindow) are made on the PRIOR window.

Standalone on purpose: standard library only, no package imports, no side
effect on import. It never starts, stops or relaunches ComfyUI.

Commands (one JSON object printed on stdout, exit 0):
  snapshot {"kind", "display"}  -> {"active": id|null, "windows": [ids]}
           ("windows" = every top-level window that exists now: the "before")
  watch    {"kind", "display", "prev", "before", "wait_s", "budget_s"}
           -> {"focus_kept": bool, "reason": str, "new_window": id|null}
  probe    {"kind", "display", "window"} -> {"title": str}  (diagnostics: reads
           one window's _NET_WM_NAME; a closed window id is a BadWindow)
Every answer also carries "x_errors": the X protocol errors that were caught.
"""
from __future__ import annotations

import json
import sys
import time

POLL_S = 0.1
STEAL_WAIT_S = 1.5   # a new window has this long (after it appears) to take focus
SETTLE_S = 0.8       # after giving focus back, watch this long for a late steal
MAX_RESTORES = 2


# ---------------------------------------------------------------------------
# the one generic loop (pure: any desk with active/clients/activate/minimize)
# ---------------------------------------------------------------------------

def watch(desk, prev, before, *, wait_s: float, budget_s: float, sleep=time.sleep, clock=time.monotonic) -> dict:
    """The browser was just told to open a new window. Find THAT window by the
    window-list diff (never by title) and, only if it took focus from `prev`,
    give focus back to `prev` (or, if refused, minimize that window)."""
    t0 = clock()
    end = t0 + max(0.0, budget_s)
    appear_end = min(end, t0 + max(0.0, wait_s))
    before = set(before or ())

    def _ans(kept, reason, new=None):
        return {"focus_kept": bool(kept), "reason": reason, "new_window": new}

    # 1. wait for a new top-level window, then for it to take focus
    first_seen = None
    stolen = None
    while True:
        cur = desk.active()
        if cur is not None and cur != prev:
            if cur in before:
                # the user moved focus to a window that already existed: leave it
                return _ans(False, "focus_moved_elsewhere")
            stolen = cur  # a window that did not exist before the open took focus
            break
        fresh = [w for w in desk.clients() if w not in before]
        now = clock()
        if fresh and first_seen is None:
            first_seen = now
        if first_seen is None and now >= appear_end:
            # a tab in an existing window, an unknown launcher, or a cold start
            # slower than wait_s: the dashboard's window may now show ComfyUI
            return _ans(False, "no_new_window")
        if first_seen is not None and (now - first_seen >= STEAL_WAIT_S or now >= end):
            if cur == prev:
                return _ans(True, "new_window_in_background", fresh[-1])
            return _ans(False, "focus_unknown", fresh[-1])
        if now >= end:
            return _ans(False, "timeout")
        sleep(POLL_S)

    # 2. the new window has focus: give it back to the prior window
    for _ in range(MAX_RESTORES):
        if clock() >= end:
            break
        desk.activate(prev)
        settle_end = min(end, clock() + SETTLE_S)
        restolen = False
        while clock() < settle_end:
            sleep(POLL_S)
            cur = desk.active()
            if cur == stolen:
                restolen = True
                break
            if cur is not None and cur != prev:
                return _ans(False, "focus_moved_elsewhere", stolen)
        if not restolen and desk.active() == prev:
            return _ans(True, "focus_restored", stolen)

    # 3. refused: move THAT new window (identified by id) out of the way
    desk.minimize(stolen)
    sleep(0.3)
    cur = desk.active()
    if cur == prev:
        return _ans(True, "new_window_minimized", stolen)
    if cur is not None and cur != stolen:
        return _ans(False, "focus_moved_elsewhere", stolen)
    return _ans(False, "restore_failed", stolen)


# ---------------------------------------------------------------------------
# X11 through libX11 + ctypes (EWMH, what wmctrl does)
# ---------------------------------------------------------------------------

class X11Desk:
    def __init__(self, display: str):
        import ctypes
        import ctypes.util
        c = ctypes
        x = c.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        self._c, self._x = c, x
        self.errors = 0
        x.XOpenDisplay.restype = c.c_void_p
        x.XOpenDisplay.argtypes = [c.c_char_p]
        x.XCloseDisplay.argtypes = [c.c_void_p]
        x.XDefaultRootWindow.restype = c.c_ulong
        x.XDefaultRootWindow.argtypes = [c.c_void_p]
        x.XInternAtom.restype = c.c_ulong
        x.XInternAtom.argtypes = [c.c_void_p, c.c_char_p, c.c_int]
        x.XGetWindowProperty.argtypes = [c.c_void_p, c.c_ulong, c.c_ulong, c.c_long, c.c_long, c.c_int,
                                         c.c_ulong, c.POINTER(c.c_ulong), c.POINTER(c.c_int),
                                         c.POINTER(c.c_ulong), c.POINTER(c.c_ulong), c.POINTER(c.c_void_p)]
        x.XFree.argtypes = [c.c_void_p]
        x.XSendEvent.argtypes = [c.c_void_p, c.c_ulong, c.c_int, c.c_long, c.c_void_p]
        x.XFlush.argtypes = [c.c_void_p]
        x.XSync.argtypes = [c.c_void_p, c.c_int]
        x.XIconifyWindow.argtypes = [c.c_void_p, c.c_ulong, c.c_int]
        x.XDefaultScreen.argtypes = [c.c_void_p]
        # Xlib's DEFAULT error handler exits the process. Count errors instead.
        self._on_error = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_void_p)(self._count_error)
        self._on_io_error = c.CFUNCTYPE(c.c_int, c.c_void_p)(self._io_error)
        x.XSetErrorHandler.argtypes = [c.c_void_p]
        x.XSetErrorHandler.restype = c.c_void_p
        x.XSetIOErrorHandler.argtypes = [c.c_void_p]
        x.XSetIOErrorHandler.restype = c.c_void_p
        x.XSetErrorHandler(c.cast(self._on_error, c.c_void_p))
        x.XSetIOErrorHandler(c.cast(self._on_io_error, c.c_void_p))
        self._dpy = x.XOpenDisplay(display.encode() if display else None)
        if not self._dpy:
            raise OSError("cannot open the X display")
        self._root = x.XDefaultRootWindow(self._dpy)

    def _count_error(self, _dpy, _event):
        self.errors += 1
        return 0

    @staticmethod
    def _io_error(_dpy):
        # The X connection is gone; Xlib exits after this returns. Say so first.
        sys.stdout.write(json.dumps({"error": "x_connection_lost"}) + "\n")
        sys.stdout.flush()
        return 0

    def close(self):
        if self._dpy:
            self._x.XCloseDisplay(self._dpy)
            self._dpy = None

    def _atom(self, name: str) -> int:
        return self._x.XInternAtom(self._dpy, name.encode(), 0)

    def _prop(self, win: int, name: str, kind: int, n: int):
        c = self._c
        at, fmt, nitems, after, data = c.c_ulong(), c.c_int(), c.c_ulong(), c.c_ulong(), c.c_void_p()
        rc = self._x.XGetWindowProperty(self._dpy, win, self._atom(name), 0, n, 0, kind,
                                        c.byref(at), c.byref(fmt), c.byref(nitems), c.byref(after), c.byref(data))
        if rc != 0 or not data.value:
            return None, 0, 0
        return data, fmt.value, nitems.value

    def _windows_prop(self, win: int, name: str) -> list:
        data, fmt, n = self._prop(win, name, 33, 4096)  # XA_WINDOW
        if data is None:
            return []
        try:
            if fmt != 32 or n == 0:
                return []
            arr = self._c.cast(data, self._c.POINTER(self._c.c_ulong))
            return [int(arr[i]) for i in range(n)]
        finally:
            self._x.XFree(data)

    def active(self):
        ws = self._windows_prop(self._root, "_NET_ACTIVE_WINDOW")
        return ws[0] if ws and ws[0] else None

    def clients(self) -> list:
        return self._windows_prop(self._root, "_NET_CLIENT_LIST")

    all_windows = clients

    def title(self, w) -> str:
        data, fmt, n = self._prop(int(w), "_NET_WM_NAME", self._atom("UTF8_STRING"), 1024)
        if data is None:
            return ""
        try:
            return self._c.string_at(data, n).decode("utf-8", "replace") if fmt == 8 else ""
        finally:
            self._x.XFree(data)

    def activate(self, w):
        c = self._c

        class _Msg(c.Structure):  # XClientMessageEvent, padded to sizeof(XEvent)
            _fields_ = [("type", c.c_int), ("serial", c.c_ulong), ("send_event", c.c_int),
                        ("display", c.c_void_p), ("window", c.c_ulong), ("message_type", c.c_ulong),
                        ("format", c.c_int), ("l", c.c_long * 5), ("pad", c.c_long * 12)]
        ev = _Msg()
        ev.type, ev.send_event, ev.display, ev.window = 33, 1, self._dpy, int(w)  # ClientMessage
        ev.message_type, ev.format = self._atom("_NET_ACTIVE_WINDOW"), 32
        ev.l[0], ev.l[1], ev.l[2] = 2, 0, 0  # source 2 = pager (a user-requested switch)
        mask = (1 << 19) | (1 << 20)  # SubstructureNotify | SubstructureRedirect
        self._x.XSendEvent(self._dpy, self._root, 0, mask, c.byref(ev))
        self._x.XSync(self._dpy, 0)

    def minimize(self, w):
        self._x.XIconifyWindow(self._dpy, int(w), self._x.XDefaultScreen(self._dpy))
        self._x.XSync(self._dpy, 0)


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------

class Win32Desk:
    SW_RESTORE, SW_SHOWMINNOACTIVE = 9, 7
    GW_OWNER, GWL_EXSTYLE, WS_EX_TOOLWINDOW = 4, -20, 0x80

    def __init__(self, user32=None, kernel32=None, enum_proto=None):
        import ctypes
        self.errors = 0
        if user32 is None:
            from ctypes import wintypes
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            H = wintypes.HWND
            user32.GetForegroundWindow.restype = H
            user32.GetWindow.restype = H
            for fn, args in (("SetForegroundWindow", [H]), ("BringWindowToTop", [H]), ("IsIconic", [H]),
                             ("IsWindowVisible", [H]), ("ShowWindowAsync", [H, ctypes.c_int]),
                             ("GetWindow", [H, ctypes.c_uint]), ("GetWindowLongW", [H, ctypes.c_int]),
                             ("GetWindowThreadProcessId", [H, ctypes.c_void_p]),
                             ("AttachThreadInput", [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL])):
                getattr(user32, fn).argtypes = args
            enum_proto = ctypes.WINFUNCTYPE(wintypes.BOOL, H, wintypes.LPARAM)
        self._enum_proto = enum_proto or (lambda f: f)
        self.u, self.k = user32, kernel32

    def close(self):
        pass

    @staticmethod
    def _h(v):
        return int(v) if v else None

    def active(self):
        return self._h(self.u.GetForegroundWindow())

    def _enum(self, keep) -> list:
        out = []

        def _cb(hwnd, _lp):
            if keep(hwnd):
                out.append(self._h(hwnd))
            return True
        self.u.EnumWindows(self._enum_proto(_cb), 0)
        return [h for h in out if h]

    def all_windows(self) -> list:
        """Every top-level window (the "before" list: anything in it is not new)."""
        return self._enum(lambda h: True)

    def clients(self) -> list:
        """Visible, unowned, non-tool top-level windows (what the taskbar shows):
        a new one of these is "a new window appeared"."""
        return self._enum(lambda h: self.u.IsWindowVisible(h) and not self.u.GetWindow(h, self.GW_OWNER)
                          and not (self.u.GetWindowLongW(h, self.GWL_EXSTYLE) & self.WS_EX_TOOLWINDOW))

    def activate(self, hwnd):
        """Give the foreground to the PRIOR window (the only window these calls touch)."""
        u = self.u
        fg = u.GetForegroundWindow()
        fg_tid = u.GetWindowThreadProcessId(fg, None) if fg else 0
        me = self.k.GetCurrentThreadId()
        # The foreground lock: share the front thread's input state first.
        attached = bool(fg_tid and fg_tid != me and u.AttachThreadInput(me, fg_tid, True))
        try:
            if u.IsIconic(hwnd):
                u.ShowWindowAsync(hwnd, self.SW_RESTORE)
            u.BringWindowToTop(hwnd)
            u.SetForegroundWindow(hwnd)
        finally:
            if attached:
                u.AttachThreadInput(me, fg_tid, False)

    def minimize(self, hwnd):
        # Async: a hung browser window cannot block this call.
        self.u.ShowWindowAsync(hwnd, self.SW_SHOWMINNOACTIVE)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def open_desk(args: dict):
    if args.get("kind") == "windows":
        return Win32Desk()
    return X11Desk(str(args.get("display") or ""))


def run(cmd: str, args: dict, desk) -> dict:
    if cmd == "snapshot":
        return {"active": desk.active(), "windows": desk.all_windows()}
    if cmd == "watch":
        return watch(desk, args.get("prev"), args.get("before") or [],
                     wait_s=float(args.get("wait_s", 5.0)), budget_s=float(args.get("budget_s", 8.0)))
    if cmd == "probe":
        return {"title": desk.title(int(args["window"]))}
    raise ValueError(f"unknown command {cmd!r}")


def main(argv: list) -> int:
    try:
        cmd, args = argv[1], json.loads(argv[2])
        desk = open_desk(args)
    except Exception as exc:  # noqa: BLE001 -- an answer, never a traceback
        sys.stdout.write(json.dumps({"error": f"start: {type(exc).__name__}"}) + "\n")
        return 2
    try:
        out = run(cmd, args, desk)
    except Exception as exc:  # noqa: BLE001
        out = {"error": f"{cmd}: {type(exc).__name__}"}
    finally:
        desk.close()
    out["x_errors"] = getattr(desk, "errors", 0)
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
    return 0 if "error" not in out else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
