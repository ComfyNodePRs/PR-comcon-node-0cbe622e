# SPDX-License-Identifier: GPL-3.0-or-later
"""InheritedOutputSink -- ONE decision about where a relaunched ComfyUI renders.

WHY THIS EXISTS
---------------
A DETACHED supervisor (Windows ``DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP|
CREATE_NO_WINDOW``; POSIX ``start_new_session`` + ``DEVNULL`` stdio; see
``__init__.py``) owns no output surface, so on relaunch it would have to
MANUFACTURE one: ``CREATE_NEW_CONSOLE`` on Windows (a new window on every
crash) or a log file on POSIX (invisible in the terminal the user is watching).
The window follows from how the supervisor was started, so the start and the
relaunch share one rule:

    **The relaunch renders into the surface the supervisor already holds.
    It NEVER creates a new one.**

THE MODEL
---------
``capture`` (at bootstrap, inside ComfyUI): does a REAL surface exist? A console
window on Windows, a tty on POSIX. If yes, the supervisor is spawned ATTACHED to
it and thereby inherits it. If no (pythonw, stdout to /dev/null, a service),
there is nothing to inherit and we stay headless-to-log -- the safe floor.

``render`` (at relaunch, inside the supervisor): hand the child the surface we
hold. Windows: default creation flags, so the child inherits our console
handles. POSIX: the fds we dup'd at startup. If the held surface has gone bad
(closed terminal, dead fd), degrade to the log -- never to a new window.

WHY THIS MODULE IS PURE
-----------------------
Every function here is a total function of its arguments. No ``os.name`` reads,
no ctypes, no subprocess constants (``CREATE_NEW_CONSOLE`` does not even exist
on the Linux CI host). That makes the whole policy table-testable on any
platform, which matters because the bug being fixed is Windows-only and the CI
that must catch its return is not.

LOCKSTEP TWIN
-------------
``supervisor.py`` is stdlib-only with no comcon_node imports: it runs stand-alone
AFTER ComfyUI has exited and must not be breakable by a half-updated package.
It therefore carries literal twins of :func:`render_plan` and the two sink
constants. ``comcon-node/tests/test_one_window_sink.py::TestDivergenceDetector``
runs both implementations over one table and asserts identical output. Change
one, change the other, or that test goes red.
"""

from __future__ import annotations

# ── sink kinds ──────────────────────────────────────────────────────────────
#: A real surface exists and the supervisor is attached to it.
SINK_INHERITED = "inherited"
#: No surface to inherit (pythonw, redirected stdio, a service). Log floor.
SINK_HEADLESS = "headless"

SINK_KINDS = (SINK_INHERITED, SINK_HEADLESS)


def detect_surface(
    os_name: str,
    has_console_window: bool,
    stdout_isatty: bool,
    stderr_isatty: bool,
) -> str:
    """Decide, at bootstrap, whether there is a surface worth inheriting.

    Windows keys on ``GetConsoleWindow() != NULL`` -- the one signal that says a
    real console WINDOW exists. ``isatty`` is deliberately NOT consulted there:
    a pythonw process can have a valid-looking handle with no window, and
    attaching to a surface the user cannot see would give us a sink that renders
    into nothing while reporting success.

    POSIX keys on ``isatty``. EITHER stream being a tty is enough: a user who
    runs ``comfyui 2>err.log`` still has a terminal we should render into, and
    demanding both would silently demote that case to the log floor.

    The failure direction is deliberate. A false HEADLESS costs visibility and
    keeps the log (recoverable, and no worse than the behaviour this replaces).
    A false INHERITED would hand the child fds pointing at nothing, which is an
    invisible worker -- so when the signal is absent we choose the floor.
    """
    if os_name == "nt":
        return SINK_INHERITED if has_console_window else SINK_HEADLESS
    return SINK_INHERITED if (stdout_isatty or stderr_isatty) else SINK_HEADLESS


def birth_plan(sink_kind: str, os_name: str) -> dict:
    """How to SPAWN the supervisor so it holds the sink (or deliberately doesn't).

    Returned as plain booleans rather than subprocess flags so the policy is
    assertable on a host where those flags do not exist.

    ``detach`` / ``no_window`` (Windows) and ``inherit_stdio`` are what actually
    decide whether a surface is held. ``new_session`` (POSIX) is NOT a sink
    decision and stays True in both plans: it is the survival semantic that
    keeps the supervisor alive when the launching shell goes away, and dropping
    it to gain visibility would trade a working supervisor for a pretty one.

    ``new_process_group`` is False in the inherited plan ON PURPOSE.
    ``CREATE_NEW_PROCESS_GROUP`` would shield the supervisor from the console's
    Ctrl+C; sharing the console means we receive it, so an explicit handler
    stands in for the shield that distinguishes Ctrl+C (defer to ComfyUI,
    keep supervising) from console-close (stop). See
    ``supervisor.py::_install_console_ctrl_handler``. Losing the shield without
    installing that handler would make Ctrl+C kill the supervisor.
    """
    if os_name == "nt":
        if sink_kind == SINK_INHERITED:
            return {
                # ATTACHED to ComfyUI's console -- this alone is what holds the
                # window. Attachment is a process property; it does NOT require
                # us to inherit the std handles.
                "detach": False,
                "new_process_group": False,
                "no_window": False,
                # SILENT BY CONSTRUCTION. DEVNULL keeps a stray print() in
                # supervisor.py from cluttering the window the user is watching.
                #
                # This is only safe ALONGSIDE the render half: with our own
                # handles NUL'd, a child spawned with stdout=None would INHERIT
                # NUL and render into nothing -- attached to a visible window and
                # writing nowhere, which is worse than the bug being fixed. The
                # relaunch therefore opens CONOUT$ explicitly rather than relying
                # on handle inheritance (supervisor.py::_open_console_sink).
                # Change one without the other and Windows goes blank.
                "inherit_stdio": False,
                "new_session": False,
            }
        return {
            "detach": True,
            "new_process_group": True,
            "no_window": True,
            "inherit_stdio": False,
            "new_session": False,
        }
    return {
        "detach": False,
        "new_process_group": False,
        "no_window": False,
        "inherit_stdio": sink_kind == SINK_INHERITED,
        "new_session": True,          # survival, not visibility -- always on
    }


def render_plan(sink_kind: str, os_name: str, inherited_fds_valid: bool) -> dict:
    """How to spawn the RELAUNCHED ComfyUI so it renders into the held sink.

    LOCKSTEP TWIN in supervisor.py -- see the module docstring.

    ``new_console`` is False for EVERY input. That is the whole point and it is
    stated as an invariant rather than a branch: there is no combination of
    platform, sink kind or degradation under which manufacturing a new window is
    the right answer. Headless keeps the log floor instead of conjuring a window
    the user never asked for -- that conjured window IS the reported bug.

    Degradation is one-way and total: an inherited sink whose fds have gone bad
    falls back to the log, never to a new surface.
    """
    use_inherited = sink_kind == SINK_INHERITED and bool(inherited_fds_valid)
    return {
        # INVARIANT, not a branch. Pinned by the divergence detector.
        "new_console": False,
        "use_inherited": use_inherited,
        "use_log": not use_inherited,
        # POSIX detachment is what survives the launching shell exiting, and
        # is orthogonal to the sink.
        "new_session": os_name != "nt",
    }


def posix_terminal_closed_is_stop() -> bool:
    """POSIX: a vanished terminal is NOT a stop intent. Windows: it IS.

    The asymmetry is deliberate and is a statement about OWNERSHIP, not about
    platform capability.

    On Windows the console is OURS -- ComfyUI (or the relaunch) is what put that
    window on screen, so closing it is an unambiguous "stop this". ``__init__.py``'s
    ``SetConsoleCtrlHandler`` maps
    ``CTRL_CLOSE_EVENT`` to a user stop.

    On POSIX the terminal belongs to the USER. They may close a tab, drop an ssh
    session, or detach a tmux pane for reasons that have nothing to do with
    ComfyUI, and a worker that stopped generating because someone closed a
    terminal would be a far worse surprise than one that kept running. So a dead
    fd degrades the SINK (fall back to the log) and changes nothing about
    supervision.
    """
    return False
