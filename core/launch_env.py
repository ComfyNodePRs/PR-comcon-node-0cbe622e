# SPDX-License-Identifier: GPL-3.0-or-later
"""Launch-environment facts: WHO is managing this ComfyUI, and how to rebuild
its command line.

Plan v3.1 §3B / §4A / §4B. Everything here is a PURE function over inputs the
caller supplies, so the whole detection + arg-rebuild surface is unit-testable
without a running ComfyUI, a Desktop install, or a worker.

TWO of these functions have a stdlib-only TWIN inside ``supervisor.py``:
``sanitize_relaunch_cmdline`` and ``apply_interpreter_flags``. supervisor.py is
deliberately "stdlib only, no comcon_node imports" (its own docstring) because
it runs as a standalone script after ComfyUI has exited, so it CANNOT import
this module. The twins are therefore LOCKSTEP copies, exactly like the existing
``_PROGRESS_FILE`` and ``_write_intent_file`` pairs in this codebase, and they
carry a divergence detector:
``comcon-node/tests/test_v31_stage1.py::TestLockstepTwins`` runs both
implementations over one table and asserts identical output. Change one, change
the other, or that test goes red.
"""

from __future__ import annotations

import os

# ── launch-context values ───────────────────────────────────────────────────
# ONE fact, one vocabulary. `macos_desktop_electron` is RETAINED verbatim
# because supervisor.py's R4 branch already matches it and JSON rows written by
# older nodes are on disk right now -- dropping it would silently re-arm
# relaunching on every fielded macOS Desktop install at upgrade time.
CONTEXT_BARE = "bare_python"
CONTEXT_MACOS_DESKTOP = "macos_desktop_electron"   # legacy value, still emitted
CONTEXT_DESKTOP = "desktop_electron"               # Desktop on any platform
CONTEXT_EXTERNAL = "external_manager"              # something else manages us

#: Every context in which comcon-node must NOT manage the ComfyUI process.
MANAGED_CONTEXTS = frozenset(
    {CONTEXT_MACOS_DESKTOP, CONTEXT_DESKTOP, CONTEXT_EXTERNAL}
)


def is_managed_context(context: str | None) -> bool:
    """True when SOMETHING ELSE owns this ComfyUI process's lifecycle."""
    return (context or CONTEXT_BARE) in MANAGED_CONTEXTS


# ── detection signals ──────────────────────────────────────────────────
# Weighted any-of. Strength reflects how uniquely each signal identifies a
# manager, and the weighting is chosen so the FAILURE MODE is deferral:
# a false positive costs a user crash auto-restart (recoverable, and Desktop
# has no crash-restart of its own so we merely match the platform); a false
# negative means two managers fighting over one process, which is not.
_STRONG = 2
_MODERATE = 1
_WEAK = 1
_DEFER_THRESHOLD = 2   # any STRONG (2), or any two moderate/weak


def _has_flag(argv: list[str], flag: str) -> bool:
    """True if `flag` appears as a whole argument or as `flag=value`."""
    return any(a == flag or a.startswith(flag + "=") for a in argv)


def _parent_chain_is_electron(ppid_comm: str | None) -> bool:
    """Parent-process corroboration.

    This is the probe that already exists at ``__init__.py`` for macOS
    (`ps -p <ppid> -o comm=`); §3B reuses it rather than inventing a second one.
    """
    low = (ppid_comm or "").lower()
    return bool(low) and ("electron" in low or "comfy" in low)


def _looks_like_desktop_venv_layout(executable: str | None, cwd: str | None) -> bool:
    """The successor Desktop layout: `<root>/venv/...` python with a sibling
    `ComfyUI/main.py`, launched with cwd == <root>.

    NEVER sufficient on its own -- see `detect_launch_context`. This shape is
    also exactly what the official MANUAL install produces (`python -m venv venv`
    beside a `ComfyUI/` checkout), so counting it alone would defer on a
    self-managed install and silently remove that user's auto-restart.
    """
    exe = executable or ""
    if f"{os.sep}venv{os.sep}" not in exe:
        return False
    if not cwd:
        return False
    # `<cwd>/ComfyUI/main.py` must exist beside the venv for the layout to match.
    return os.path.isdir(os.path.join(cwd, "ComfyUI"))


def detect_launch_context(
    argv: list[str] | None,
    executable: str | None,
    ppid_comm: str | None,
    cwd: str | None,
    platform_name: str,
) -> str:
    """Return the launch context for this ComfyUI process (§3B).

    Pure: every input is supplied by the caller, so this is fully table-testable.
    """
    argv = list(argv or [])
    score = 0
    electron_parent = _parent_chain_is_electron(ppid_comm)

    # STRONG -- archived Desktop always passed BOTH of these.
    if _has_flag(argv, "--front-end-root") and _has_flag(argv, "--base-directory"):
        score += _STRONG

    # STRONG -- successor Desktop injects its own feature flags. `show_signin_button`
    # is a Desktop UI affordance; nothing else sets it.
    if any(
        a.startswith("show_signin_button")
        for i, a in enumerate(argv)
        if i > 0 and argv[i - 1] == "--feature-flag"
    ) or any("show_signin_button" in a for a in argv if a.startswith("--feature-flag=")):
        score += _STRONG

    # MODERATE -- an Electron/Comfy parent process.
    if electron_parent:
        score += _MODERATE

    # MODERATE, CORROBORATION-GATED: the venv layout
    # counts ONLY alongside the parent chain. Layout describes where files sit;
    # the parent chain describes who is actually running us, and only the second
    # distinguishes a manager from a directory shape.
    if _looks_like_desktop_venv_layout(executable, cwd) and electron_parent:
        score += _MODERATE

    # WEAK -- the successor's default extra arg. A user may pass it themselves.
    if _has_flag(argv, "--enable-manager"):
        score += _WEAK

    # Legacy macOS probe, retained verbatim so behaviour on macOS Desktop is
    # unchanged from the shipped implementation.
    exe = executable or ""
    if platform_name == "darwin" and (
        ".app" in exe or "Electron" in exe or electron_parent
    ):
        return CONTEXT_MACOS_DESKTOP

    if score >= _DEFER_THRESHOLD:
        return CONTEXT_DESKTOP
    return CONTEXT_BARE


# ── relaunch command reconstruction ──────────────────────────────
# LOCKSTEP TWIN in supervisor.py -- see the module docstring.

DISABLE_AUTO_LAUNCH = "--disable-auto-launch"


def sanitize_relaunch_cmdline(cmdline: list[str], suppress_auto_launch: bool = True) -> list[str]:
    """Return `cmdline` with auto-launch suppressed for a SUPERVISOR relaunch.

    §4A. We ADD ``--disable-auto-launch`` rather than stripping ``--auto-launch``:
    the Windows portable build never passes ``--auto-launch`` at all -- it passes
    ``--windows-standalone-build``, and ComfyUI's own post-parser does
    ``if args.windows_standalone_build: args.auto_launch = True`` followed by
    ``if args.disable_auto_launch: args.auto_launch = False``. The disable flag is
    evaluated LAST and therefore wins in every case, so one added flag covers the
    explicit flag, the standalone implication, and the already-off case (where it
    is inert). A strip-only fix would be a no-op on the most common Windows
    install.

    IDEMPOTENT: adding the flag twice is impossible, which matters because §4A
    applies this at BOTH argv-capture and relaunch-read.

    `suppress_auto_launch=False` is the §4A self-heal path: a ComfyUI that
    REJECTS the flag (a fork, a wrapper, or a future removal) must not be
    relaunched into a crash loop over a browser-tab nicety.
    """
    out = [a for a in (cmdline or [])]
    if not suppress_auto_launch:
        return [a for a in out if a != DISABLE_AUTO_LAUNCH]
    if DISABLE_AUTO_LAUNCH not in out:
        out.append(DISABLE_AUTO_LAUNCH)
    return out


def apply_interpreter_flags(python_exe: str, script_args: list[str],
                            interpreter_flags: list[str] | None) -> list[str]:
    """Rebuild the full argv with PYTHON INTERPRETER flags restored (§4B).

    ``[sys.executable] + sys.argv`` cannot see interpreter flags: ``-s`` never
    appears in ``sys.argv``. Both the Windows portable launcher
    (``python_embeded\\python.exe -s ComfyUI\\main.py ...``) and the successor
    Desktop launch spec (``args: ['-s', 'ComfyUI/main.py', ...]``) pass it, so a
    relaunch that drops it silently re-enables user site-packages and changes
    import semantics.

    POSITION IS LOAD-BEARING: the flags go BEFORE the script path. After it they
    would be arguments to ComfyUI, which argparse rejects -- manufacturing
    exactly the crash-loop §4A exists to prevent.

    Only ``-s`` is restored. ``-E`` / ``-I`` are deliberately NOT: they change
    environment/path semantics (``-I`` implies ``-s -E`` and more), and adding
    them where they were not originally present can break a relaunch that works
    today. ``-s`` is the one flag with a faithful 1:1 mapping from
    ``sys.flags.no_user_site``.
    """
    allowed = [f for f in (interpreter_flags or []) if f == "-s"]
    return [python_exe] + allowed + list(script_args)
