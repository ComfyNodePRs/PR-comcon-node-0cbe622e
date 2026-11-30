# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""Helpers for comcon-node ↔ supervisor communication.

Used by __init__.py (bootstrap) and connection/messages.py (live toggle updates).
The supervisor script (comcon-node/runtime/supervisor.py) MUST NOT import this module  - 
it must remain stdlib-only and standalone.
"""

import json
import os
import socket
import threading
import time

from . import state
from .config import get_data_dir, load_config, open_private
from .state import diag, _config_lock

_SUPERVISOR_JSON = "comcon_supervisor.json"
# LOCKSTEP with supervisor.py _HALTED_FILE: the supervisor writes this file when
# it gives up after MAX_ATTEMPTS consecutive failed relaunches. Keep in sync.
_HALTED_FILE = "comcon_supervisor_halted.json"
# LOCKSTEP with supervisor.py _PROGRESS_FILE: the supervisor writes this
# each adopt-wait poll cycle while a relaunched ComfyUI is coming back up. Keep
# in sync (supervisor.py is stdlib-only and cannot import this module).
_PROGRESS_FILE = "comcon_supervisor_progress.json"
_IPC_HOST = "127.0.0.1"
_IPC_PORT = 17188

# The graceful-stop intent file (JSON content).
# LOCKSTEP: the intent JSON schema is duplicated in supervisor.py (which MUST stay
# stdlib-only and cannot import this module). Change both files together.
INTENT_FILE = "comcon_graceful_stop"
INTENT_VERSION = 1

# The single desired-run-state marker (SSOT single-master). It records
# what the USER wants -- "running" the moment ComfyUI starts, "stopped" on any
# clean user-initiated stop/quit/logout. The boot-time recovery guard
# (boot_recovery_guard.py, stdlib-only, cannot import this module) reads it to
# decide whether an at-boot relaunch is warranted: "running" means the box went
# down while the user wanted it up (crash/unclean shutdown) -> recover; "stopped"
# or absent means leave it off, so a clean stop does not come back on the next boot.
# LOCKSTEP with boot_recovery_guard.py DESIRED_STATE_FILE / schema. Change both.
DESIRED_STATE_FILE = "comcon_desired_state.json"
DESIRED_STATE_VERSION = 2  # v2 = Ctrl-C / kill / launcher-quit recorded as stops; boot autostart trusts only v2


def get_supervisor_json_path(data_dir: str | None = None) -> str:
    if data_dir is None:
        data_dir = get_data_dir()
    return os.path.join(data_dir, _SUPERVISOR_JSON)


def read_supervisor_json(data_dir: str | None = None) -> dict:
    path = get_supervisor_json_path(data_dir)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def read_and_clear_halted(data_dir: str | None = None) -> dict | None:
    """Return the supervisor halted-state record (and delete the file), or None.

    The supervisor writes comcon_supervisor_halted.json and exits when it gives
    up after MAX_ATTEMPTS consecutive failed relaunches. Nothing surfaced that
    file, so the operator saw ComfyUI simply gone with no reason. On a fresh
    manual start the bootstrap calls this to surface WHY auto-restart had stopped
    (timestamp / reason / attempts) and clears the record so the new supervisor
    starts from a clean slate. Returns None when no halt is recorded.

    A malformed file still returns a record ({"reason": "..."}) so the caller can
    warn, and is still cleared, so a corrupt file cannot wedge every future start.
    """
    if data_dir is None:
        data_dir = get_data_dir()
    path = os.path.join(data_dir, _HALTED_FILE)
    if not os.path.isfile(path):
        return None
    record: dict
    try:
        with open(path, "r", encoding="utf-8") as f:
            record = json.load(f)
        if not isinstance(record, dict):
            record = {"reason": "supervisor halted (unrecognized record)"}
    except (OSError, json.JSONDecodeError, ValueError):
        record = {"reason": "supervisor halted (unreadable record)"}
    try:
        os.unlink(path)
    except OSError:
        pass
    return record


def read_supervisor_progress(data_dir: str | None = None) -> dict | None:
    """Return the supervisor adopt-wait staged-progress record, or None.

    During the slow post-crash restart window the supervisor writes
    comcon_supervisor_progress.json each poll cycle ({message, elapsed_sec,
    updated_at}) so the console can tell the operator WHY ComfyUI is taking a
    minute or two to come back (custom-node prestartup) instead of them assuming
    it hung and killing it. The supervisor clears the file the moment it adopts
    the fresh instance, so a lingering record means the wait is still in flight
    (or the supervisor died mid-wait -- callers should treat a stale updated_at
    as advisory). Returns None when no wait is in progress or the record is
    unreadable: this is an advisory surface, never a control input.
    """
    if data_dir is None:
        data_dir = get_data_dir()
    path = os.path.join(data_dir, _PROGRESS_FILE)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            record = json.load(f)
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    return record


def write_supervisor_json(data: dict, data_dir: str | None = None,
                          attempts: int = 3, _sleep=time.sleep) -> bool:
    """Atomically write comcon_supervisor.json. Returns True on success.

    Retries a transient failure (AV/indexer holding the file on Windows) and is
    LOUD when it finally fails (a silent debug-level failure would leave no
    trace of why stop-recording or the supervisor misbehaved)."""
    path = get_supervisor_json_path(data_dir)
    tmp = path + ".tmp"
    last = None
    for i in range(max(1, attempts)):
        try:
            # 0600: the record holds an environment snapshot for relaunch.
            with open_private(tmp) as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, path)
            return True
        except OSError as exc:
            last = exc
            if i + 1 < attempts:
                _sleep(0.2 * (i + 1))
    diag.warning("[Comcon] could not write the supervisor record %s after %d tries: %s",
                   path, max(1, attempts), last)
    return False


def update_supervisor_json_field(key: str, value, data_dir: str | None = None) -> None:
    """Read-modify-write a single field in comcon_supervisor.json (thread-safe via _config_lock)."""
    with _config_lock:
        data = read_supervisor_json(data_dir)
        if not data:
            return  # no supervisor JSON yet; skip silently
        data[key] = value
        write_supervisor_json(data, data_dir)


def push_ipc_command(cmd_type: str, extra: dict | None = None) -> bool:
    """Best-effort push of a newline-framed JSON command to the supervisor IPC
    socket (127.0.0.1:17188). Returns True if it was delivered.

    Connection errors are not raised -- but they are now REPORTED (False):
    request_stop needs to know whether anything will actually stop ComfyUI.
    """
    msg_obj = {"type": cmd_type}
    if extra:
        msg_obj.update(extra)
    # The supervisor acts only on THIS install's
    # per-boot token, read from the real data dir (core/ipc_token.py, the master).
    try:
        from . import ipc_token as _ipc_token
        msg_obj["token"] = _ipc_token.read(get_data_dir())
    except Exception as exc:
        diag.warning("[Comcon] IPC token unavailable (%s); the supervisor will refuse %s",
                     exc, cmd_type)
    msg = json.dumps(msg_obj) + "\n"
    try:
        with socket.create_connection((_IPC_HOST, _IPC_PORT), timeout=1.0) as s:
            s.sendall(msg.encode("utf-8"))
        return True
    except OSError:
        return False


def ipc_port_held(timeout: float = 0.3) -> bool:
    """True while something accepts on the supervisor IPC port. A supervisor that
    removed its pid file can still hold it for a moment:
    a launcher take-over waits for this to go False too, so the next supervisor binds
    a free port. Sends nothing; the supervisor drops an empty connection."""
    try:
        with socket.create_connection((_IPC_HOST, _IPC_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def push_ipc_update(auto_restart_on_crash: bool) -> None:
    """Backward-compat wrapper (messages.py:626 + tests depend on this name).

    Delegates to push_ipc_command with the legacy "settings" message shape.
    """
    push_ipc_command("settings", {"auto_restart_on_crash": auto_restart_on_crash})


# ---------------------------------------------------------------------------
# Graceful-stop intent file
# LOCKSTEP: intent JSON schema is duplicated in supervisor.py; change together.
# Schema: {"version", "action", "pid", "launch_id", "written_at", "source"}
# plus an optional "reason" that only the supervisor's IPC stop writes
# (e.g. "fleet_sync"); this writer never sets it.
# action: "stop" | "restart" | "handoff" (this pid is
# handing over (os.execv) to its own successor -- the supervisor waits for it, never relaunches).
# ---------------------------------------------------------------------------

def get_intent_path(data_dir: str | None = None) -> str:
    if data_dir is None:
        data_dir = get_data_dir()
    return os.path.join(data_dir, INTENT_FILE)


def write_intent(action: str = "stop", source: str = "unknown",
                 data_dir: str | None = None,
                 record_user_stop: bool = False) -> None:
    """Atomically write the graceful-stop intent file. NEVER raises.

    pid is this process's pid; launch_id is read live from core.state so a
    fresh bootstrap value is honoured. Written BEFORE any termination by the
    sanctioned stop paths so it survives hard-kill.

    record_user_stop: the intent file and the desired-run-state marker
    answer two DIFFERENT questions. The intent file tells the supervisor "do not
    relaunch right now" -- correct for BOTH a user quit AND an OS shutdown/reboot.
    The desired-state marker records what the USER wants ACROSS a reboot, so it
    must flip to "stopped" ONLY for a genuine user-initiated stop (console close,
    in-app/CLI stop). An OS shutdown/reboot while ComfyUI was running (Windows
    CTRL_SHUTDOWN_EVENT, an auto Windows-Update reboot, atexit during shutdown)
    is treated like a crash for recovery: leave the marker "running" so the boot
    guard resumes next boot. Callers pass record_user_stop=True only for that
    genuine user stop; the default (False) leaves the marker untouched.
    """
    global _termination_recorded, _intent_seq, _recorded_user_stop
    path = get_intent_path(data_dir)
    payload = {
        "version": INTENT_VERSION,
        "action": action,
        "pid": os.getpid(),
        "launch_id": state.launch_id,
        "written_at": time.time(),
        "source": source,
    }
    # Flag + intent + marker are ONE step under _marker_lock,
    # so the invariant reconciler (another thread) can never read "not
    # terminating", lose the CPU to this handler, and then write "running" over
    # the stop this just recorded. The flag is set FIRST so a reconciler that
    # takes the lock next always sees it.
    with _marker_lock:
        # This process's termination is now classified; the atexit fallback must
        # not re-decide (and must not overwrite a restart intent with a stop).
        _termination_recorded = True
        _intent_seq += 1
        if action == "stop":
            _recorded_user_stop = bool(record_user_stop)
        _write_intent_payload(path, payload)
        _write_stop_marker_if_user(action, source, data_dir, record_user_stop)


def _write_intent_payload(path, payload) -> None:
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, path)
    except OSError as exc:
        diag.debug("[Comcon] supervisor_link: could not write intent: %s", exc)


def _write_stop_marker_if_user(action, source, data_dir, record_user_stop) -> None:

    # Flip the desired-run-state marker to "stopped" ONLY for a genuine
    # user-initiated stop (record_user_stop). A "restart" intent, an OS
    # shutdown/reboot, and the atexit fallback all leave the marker "running" so
    # the boot guard resumes ComfyUI next boot -- a clean reboot while running is
    # treated like a crash for recovery. Best-effort: desired-state is advisory
    # recovery input, never a control path, and must not wedge a stop.
    if action == "stop" and record_user_stop:
        try:
            write_desired_state("stopped", source=source, data_dir=data_dir)
        except Exception as exc:
            diag.debug(
                "[Comcon] supervisor_link: could not record desired-state stop: %s", exc)


def assert_recorded_stop(data_dir: str | None = None) -> bool:
    """Belt and braces for the supervisor-less topology (no supervisor to run
    _reconcile_stopped_marker at exit): at interpreter exit, if THIS process
    recorded a USER stop, make sure the marker says "stopped". Returns True if
    it had to rewrite. Never raises."""
    try:
        with _marker_lock:
            if _recorded_user_stop is not True:
                return False
            if read_desired_state(data_dir).get("state") == "stopped":
                return False
            write_desired_state("stopped", source="exit_assert", data_dir=data_dir)
        diag.warning("[Comcon] Run-state marker was not 'stopped' at exit after a "
                       "user stop -- corrected")
        return True
    except Exception as exc:
        diag.debug("[Comcon] exit marker assert failed: %s", exc)
        return False


# ---------------------------------------------------------------------------
# How did this ComfyUI end? (single seam)
# ---------------------------------------------------------------------------
# The marker is cleared ONLY by an explicit user stop and NEVER by a crash, OS
# shutdown/reboot, logout, power loss or supervisor exit; when it is ambiguous,
# do not autostart.
#
#   sigint  (Ctrl-C, every OS)                    -> user stop
#   sigterm during OS shutdown / logout           -> NOT a user stop (keep "running")
#   sigterm otherwise (kill, launcher quit)        -> user stop
#   atexit with no earlier classification          -> same rule as sigterm
#   a crash (uncaught exception, os._exit, power)  -> never reaches here
#   POSIX terminal close (SIGHUP)                  -> not handled: by the locked
#       output_sink.posix_terminal_closed_is_stop() ruling the worker keeps
#       running (supervisor relaunches), so "running" stays TRUE.
# A FRESH sanctioned intent for this pid (the supervisor's stop_child /
# restart_child, the panel's request_stop) already records what happened and is
# never overwritten (so a remote Restart is not rewritten into a stop by this
# process's own SIGTERM handler).
_termination_recorded = False
# Serialises every marker write that depends on this process's
# termination state (write_intent, reconcile_running_marker, the request_stop
# rollback, the exit assert). RLock: a signal handler can run on the main thread
# while that same thread is inside write_intent.
_marker_lock = threading.RLock()
_intent_seq = 0                      # bumped on every write_intent
_recorded_user_stop = None           # True/False once a stop intent was written here
_SANCTIONED_INTENT_SOURCES = ("ipc", "api")
_SANCTIONED_INTENT_TTL_S = 120.0


def _session_or_os_ending():
    try:
        from ..runtime import os_lifecycle
        return os_lifecycle.session_or_os_ending()
    except Exception as exc:
        diag.debug("[Comcon] os_lifecycle probe unavailable: %s", exc)
        return None


def classify_termination(kind: str) -> "tuple[bool, str]":
    """Return (is_user_stop, intent_source) for kind in sigint/sigterm/atexit."""
    if kind == "sigint":
        return True, "ctrl_c"
    if kind == "ctrl_break":
        return True, "ctrl_break"
    ending = _session_or_os_ending()
    if ending:
        return False, ending
    return True, kind


def _fresh_sanctioned_intent(data_dir: str | None) -> bool:
    rec = read_intent(data_dir)
    if not isinstance(rec, dict):
        return False
    try:
        fresh = (time.time() - float(rec.get("written_at", 0))) <= _SANCTIONED_INTENT_TTL_S
    except (TypeError, ValueError):
        return False
    return (fresh and rec.get("source") in _SANCTIONED_INTENT_SOURCES
            and rec.get("pid") == os.getpid())


def another_live_comfyui_owns(data_dir: str | None = None) -> bool:
    """True ONLY when the supervisor record POSITIVELY names a DIFFERENT pid that
    is DEFINITELY alive AND is still that record's process (not a reused pid). Missing / unreadable record, no pid, a dead pid, or our
    own pid -> False (so stop-recording is never silently disabled by a missing
    or unreadable record)."""
    try:
        rec = read_supervisor_json(data_dir)
        pid = int(rec.get("comfyui_pid"))
    except Exception:
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        from .proc_info import pid_definitely_alive, record_identity
    except Exception:
        return False
    # Pid reuse: a live pid only counts as the recorded
    # ComfyUI if it started no later than the record's launched_at. A recycled
    # pid, a missing launched_at or an unreadable start time -> NOT an owner, so
    # this process still records its stop (when unsure, never autostart).
    return pid_definitely_alive(pid) and record_identity(pid, rec) == "match"


def stop_recording_enabled(data_dir: str | None = None) -> bool:
    """THE one predicate for "may this process record ComfyUI's termination?".
    Shared by record_termination and the bootstrap "running" marker write, so
    the marker can never say "running" while stop-recording is disabled."""
    return not another_live_comfyui_owns(data_dir)


def record_termination(kind: str, data_dir: str | None = None) -> None:
    """Record how this ComfyUI is ending. NEVER raises (runs in signal/atexit).

    A process must not record a termination when the supervisor record
    positively names a DIFFERENT, LIVE ComfyUI -- that is someone else's worker
    (e.g. a test that merely imported comcon-node). In EVERY other case (record
    missing, unreadable, dead pid, our pid) it records: when unsure, never
    autostart after a stop."""
    global _termination_recorded, _intent_seq
    if not stop_recording_enabled(data_dir):
        return
    try:
        if kind == "atexit" and _termination_recorded:
            return
        with _marker_lock:
            if _fresh_sanctioned_intent(data_dir):
                # A termination IS being recorded now (the sanctioned intent
                # stays as its record): bump the sequence so an in-flight
                # request_stop rollback cannot undo it.
                _termination_recorded = True
                _intent_seq += 1
                return
        # Classification probes can take seconds: done OUTSIDE the lock (the
        # marker still says "running" meanwhile, so the reconciler has nothing
        # to write), then flag + intent + marker land atomically in write_intent.
        user_stop, source = classify_termination(kind)
        write_intent("stop", source, data_dir=data_dir, record_user_stop=user_stop)
    except Exception as exc:
        diag.debug("[Comcon] record_termination(%s) failed: %s", kind, exc)
    finally:
        assert_recorded_stop(data_dir)


# Intent sources that ARE user stops (the classifier encodes its verdict in the
# source). "os_shutdown" / "logout" are not. LOCKSTEP with supervisor.py
# _USER_STOP_SOURCES (pinned by test_marker_invariant.py).
USER_STOP_SOURCES = ("api", "ipc", "ctrl_c", "ctrl_break", "console_close",
                     "sigterm", "atexit")
RECONCILE_INTERVAL_S = 60.0


def _stop_in_progress(data_dir: str | None) -> bool:
    """Any stop/restart intent addressed to THIS pid means a stop was requested
    for this very process. Deliberately NO age limit: a shutdown that
    hangs past the supervisor's 600s INTENT_TTL is still a stop in progress, and
    the reconciler must never mask it by writing "running". (A pid-reused stale
    intent only ever errs toward NOT writing "running" -- never start on a doubt.)"""
    rec = read_intent(data_dir)
    return isinstance(rec, dict) and rec.get("pid") == os.getpid() and \
        rec.get("action") in ("stop", "restart")


def _before_write_hook() -> None:
    """Test seam: runs inside the lock just before the reconciler re-checks."""


def reconcile_running_marker(data_dir: str | None = None) -> bool:
    """INVARIANT: a live ComfyUI never carries a "stopped" marker.

    Called at startup and every RECONCILE_INTERVAL_S by the owning process.
    Rewrites the marker to "running" (and logs) when it says anything else --
    stopped, missing, corrupt, old version -- UNLESS this process is on its way
    out (a termination was classified here, or a fresh stop/restart intent for
    this pid exists) or another ComfyUI is the recorded owner (two installs:
    reconciling for the wrong one would make the boot hook start the one the
    user stopped). Returns True if it rewrote. Never raises.
    """
    try:
        # Cheap early-outs outside the lock; ALL guards are re-evaluated inside
        # it, immediately before the write.
        if _termination_recorded or _stop_in_progress(data_dir):
            return False
        if read_supervisor_json(data_dir).get("comfyui_pid") != os.getpid():
            return False
        with _marker_lock:
            _before_write_hook()
            if _termination_recorded or _stop_in_progress(data_dir):
                return False
            rec = read_desired_state(data_dir)
            try:
                ok_version = int(rec.get("version", 0)) >= DESIRED_STATE_VERSION
            except (TypeError, ValueError):
                ok_version = False
            if rec.get("state") == "running" and ok_version:
                return False
            write_desired_state("running", source="reconcile", data_dir=data_dir)
        diag.warning(
            "[Comcon] Run-state marker said %r while this ComfyUI is running -- "
            "reconciled to 'running' (after a reboot ComfyUI will start again)",
            rec.get("state"),
        )
        return True
    except Exception as exc:
        diag.debug("[Comcon] marker reconcile failed: %s", exc)
        return False


def read_intent(data_dir: str | None = None) -> dict:
    """Return the parsed intent JSON, or {} if absent/empty/unparseable."""
    path = get_intent_path(data_dir)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def _read_raw(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _restore_marker(path, raw) -> None:
    """Put a small state file back exactly as it was (None = it did not exist)."""
    try:
        if raw is None:
            if os.path.exists(path):
                os.unlink(path)
            return
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(raw)
        os.replace(tmp, path)
    except OSError as exc:
        diag.warning("[Comcon] could not restore the run-state marker: %s", exc)


STOP_UNAVAILABLE_REASONS = ("no_supervisor", "managed_context", "other")


class StopUnavailable(RuntimeError):
    """No supervisor received the stop, so nothing will stop ComfyUI.

    `reason` is one of
    STOP_UNAVAILABLE_REASONS and travels to the dashboard in WORKER_STOP_RESULT.
    """

    def __init__(self, message: str = "", reason: str = "other"):
        super().__init__(message)
        self.reason = reason if reason in STOP_UNAVAILABLE_REASONS else "other"


def stop_unavailable_reason() -> str:
    """Why no supervisor received a stop, derived from the ONE spawn decision
    the bootstrap recorded (state.SUPERVISOR_SPAWN_DECISION). A managed launch
    context or the COMCON_NO_SUPERVISOR opt-out means ComfyUI is run by
    something else (managed_context); anything else means we would manage it
    but no supervisor is there (no_supervisor)."""
    why = str(state.SUPERVISOR_SPAWN_DECISION.get("reason") or "")
    if why.startswith(("managed_context", "env_opt_out")):
        return "managed_context"
    return "no_supervisor"


def request_stop(action: str = "stop", data_dir: str | None = None) -> bool:
    """Node-side sanctioned stop/restart request. Returns True if delivered.

    Durable-first ordering is MANDATORY: write the intent file to disk
    FIRST, then notify the supervisor over IPC, so a kill that follows is
    classified correctly.

    If the IPC push is NOT
    delivered (no supervisor -- a managed launcher, or the supervisor died),
    nothing will stop ComfyUI. Leaving the intent + a "stopped" marker behind
    produced exactly the forbidden state: a RUNNING ComfyUI whose marker says
    stopped (the boot hook would then keep it off after a reboot, and the
    remote Stop reported "stopping" while nothing stopped). So an undelivered
    request is rolled back -- marker back to "running", intent removed -- and a
    stop raises StopUnavailable so the caller reports the truth (fail-soft:
    we still never kill another manager's child ourselves).
    """
    # The API/CLI stop is a genuine user action, so a "stop" (not a "restart")
    # records desired-state "stopped". A "restart" leaves it "running".
    global _termination_recorded, _recorded_user_stop
    marker_path = get_desired_state_path(data_dir)
    with _marker_lock:
        prev_recorded = _termination_recorded
        prev_user_stop = _recorded_user_stop
        prev_marker = _read_raw(marker_path)
        prev_intent = _read_raw(get_intent_path(data_dir))
        write_intent(action, source="api", data_dir=data_dir,
                     record_user_stop=(action == "stop"))
        my_seq = _intent_seq
    if push_ipc_command(action + "_child"):
        return True
    rolled_back = False
    with _marker_lock:
        # Undo ONLY our own write: if anything recorded a termination after us
        # (a Ctrl-C landing while the IPC push was failing), that record wins and
        # nothing is rolled back. Never reset an EARLIER _termination_recorded.
        if _intent_seq == my_seq:
            _restore_marker(get_intent_path(data_dir), prev_intent)
            _termination_recorded = prev_recorded
            _recorded_user_stop = prev_user_stop
            if action == "stop":
                # Restore the marker EXACTLY as it was before this request.
                _restore_marker(marker_path, prev_marker)
            rolled_back = True
    if action == "stop":
        if rolled_back:
            diag.warning("[Comcon] Stop requested but no supervisor received it -- "
                           "ComfyUI keeps running; run state restored to what it was")
        else:
            diag.warning("[Comcon] Stop requested but no supervisor received it -- "
                           "a later stop (e.g. Ctrl-C) was recorded meanwhile and stands")
        raise StopUnavailable("no supervisor received the stop",
                              reason=stop_unavailable_reason())
    diag.warning("[Comcon] %s requested but no supervisor received it", action)
    return False


# ---------------------------------------------------------------------------
# Desired-run-state marker -- SSOT single-master.
# LOCKSTEP: DESIRED_STATE_FILE + payload schema duplicated in boot_recovery_guard.py
# (stdlib-only, standalone; cannot import this module). Change both together.
# Schema: {"version", "state", "source", "updated_at"} where state in
# {"running", "stopped"}.
# ---------------------------------------------------------------------------

def get_desired_state_path(data_dir: str | None = None) -> str:
    if data_dir is None:
        data_dir = get_data_dir()
    return os.path.join(data_dir, DESIRED_STATE_FILE)


def write_desired_state(state: str, source: str = "unknown",
                        data_dir: str | None = None) -> None:
    """Atomically write the desired-run-state marker. NEVER raises.

    state is "running" (set when ComfyUI starts) or "stopped" (set on a clean
    user-initiated stop). Written durably-first so a hard-kill right after cannot
    lose it -- the boot guard depends on it to decide crash-recovery.
    """
    path = get_desired_state_path(data_dir)
    payload = {
        "version": DESIRED_STATE_VERSION,
        "state": state,
        "source": source,
        "updated_at": time.time(),
    }
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, path)
    except OSError as exc:
        diag.debug("[Comcon] supervisor_link: could not write desired-state: %s", exc)


def read_desired_state(data_dir: str | None = None) -> dict:
    """Return the parsed desired-state marker, or {} if absent/unreadable/non-dict."""
    path = get_desired_state_path(data_dir)
    try:
        with open(path, "r", encoding="utf-8") as f:
            record = json.load(f)
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    if not isinstance(record, dict):
        return {}
    return record


def should_recover_on_boot(data_dir: str | None = None) -> bool:
    """True iff the last recorded desired-state was "running" (crash-recover).

    "stopped" (clean stop) or an absent/unreadable marker (never started, or a
    conservative first-ever boot) both return False: leave ComfyUI off.
    """
    return read_desired_state(data_dir).get("state") == "running"


# Windows console control events (winuser.h). CTRL_CLOSE_EVENT is the user
# closing the console window -- a genuine user stop. CTRL_SHUTDOWN_EVENT fires on
# EVERY clean OS shutdown/reboot (including an automatic Windows-Update reboot at
# 3am), which is NOT a user stop and must resume next boot.
CTRL_CLOSE_EVENT = 2
CTRL_SHUTDOWN_EVENT = 6


def console_event_is_user_stop(ctrl_type: int) -> bool:
    """True iff a Windows console control event is a user-initiated stop.

    Only CTRL_CLOSE_EVENT (2) counts: the user closed the console window and
    wants ComfyUI off. CTRL_SHUTDOWN_EVENT (6) is the OS going down -- treat like
    a crash so the boot guard resumes ComfyUI (leave desired-state "running").
    """
    return ctrl_type == CTRL_CLOSE_EVENT
