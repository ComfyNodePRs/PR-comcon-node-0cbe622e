"""
comcon-node/power_tools/async_command.py
========================================
Async WebSocket command runner.

The backend issues a power-tool command with a command_id; the worker accepts it
immediately (an ack, so the backend request returns fast) and executes the work
OFF the WebSocket receive loop on a daemon thread. Progress is reported back over
the control WebSocket as POWERTOOL_STATUS frames (see progress.py), each tagged
with the command_id for request/response correlation.

This is the async path that keeps long operations OUT of the 30s HTTP tunnel: a
large model download or a custom-node install plus ComfyUI restart can run for
minutes while the WS heartbeat (websocket.py run_forever ping_interval=30,
ping_timeout=10) holds the socket open and progress frames report liveness. A
worker function may drive a long child process with subprocess.Popen and stream
its output through the injected reporter; Session 06 adds the real install and
download workers on top of this scaffolding.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

try:
    from .progress import ProgressReporter, POWERTOOL_STATUS
except ImportError:  # executed directly as a script for the __main__ self-test
    from progress import ProgressReporter, POWERTOOL_STATUS

diag = logging.getLogger("comcon_node.power_tools.async_command")

POWERTOOL_ACK = "POWERTOOL_ACK"

# command_ids whose worker thread is still running. A second
# frame with the same command_id (a replayed / duplicated POWERTOOL_* frame)
# while the first runs is ignored: no second thread, no second ack, and no
# failure frame (which would settle the FIRST command as failed).
_inflight_lock = threading.Lock()
_inflight: set = set()


def command_in_flight(command_id: str) -> bool:
    with _inflight_lock:
        return command_id in _inflight


class AsyncCommandHandle:
    """Result of run_async_command: the immediate ack plus the worker thread so a
    caller (or a test) can observe completion without blocking the WS loop."""

    def __init__(self, command_id: str, ack: dict, thread: threading.Thread) -> None:
        self.command_id = command_id
        self.ack = ack
        self.thread = thread


def run_async_command(
    command_id: str,
    fn: Callable[[ProgressReporter], None],
    send: Optional[Callable] = None,
    reporter: Optional[ProgressReporter] = None,
) -> AsyncCommandHandle:
    """Run fn(reporter) on a daemon thread and return an immediate ack.

    fn receives a ProgressReporter and uses it to emit POWERTOOL_STATUS progress
    frames. The WebSocket receive loop is never blocked: the work runs off-thread
    and reports over WS, entirely off the 30s HTTP tunnel. On an unhandled
    exception in fn, a terminal failure frame is emitted (no silent
    failures) instead of the thread dying quietly.

    Returns None (and starts nothing) when a command with the same command_id
    is still running (de-duplication).
    """
    if not command_id:
        raise ValueError("command_id is required")
    with _inflight_lock:
        if command_id in _inflight:
            diag.warning(
                "[Comcon] power-tool command %s already running; duplicate ignored",
                command_id,
            )
            return None
        _inflight.add(command_id)
    reporter = reporter or ProgressReporter(command_id, send=send)

    def _runner() -> None:
        try:
            _run_body()
        finally:
            with _inflight_lock:
                _inflight.discard(command_id)

    def _run_body() -> None:
        try:
            reporter.start()
            fn(reporter)
        except Exception as exc:
            diag.exception(
                "[Comcon] power-tool command failed command_id=%s: %s",
                command_id, exc,
            )
            try:
                # An exception may carry structured status flags
                # (download.DownloadError.status_flags, e.g. kept_partial).
                reporter.fail(str(exc), flags=getattr(exc, "status_flags", None))
            except Exception:
                diag.exception(
                    "[Comcon] could not report power-tool failure command_id=%s",
                    command_id,
                )

    thread = threading.Thread(
        target=_runner,
        daemon=True,
        name="comcon-powertool-%s" % (command_id[:8],),
    )
    try:
        thread.start()
    except Exception:
        with _inflight_lock:
            _inflight.discard(command_id)
        raise

    ack = {"type": POWERTOOL_ACK, "command_id": command_id, "accepted": True}
    return AsyncCommandHandle(command_id, ack, thread)


if __name__ == "__main__":
    # No pytest harness for comcon-node: this self-test proves a fake 3-step
    # command acks immediately and reports 3 progress frames plus a final 100
    # percent, every frame correlated by command_id, via a fake send (no real
    # WebSocket required).
    import sys

    frames = []

    def _fake_send(frame):
        frames.append(frame)
        return True

    cid = "selftest-cmd-0001"
    reporter = ProgressReporter(cid, send=_fake_send, min_interval_s=0.0)

    def _three_step(rep):
        for i, pct in enumerate((33, 66, 99), start=1):
            rep.update(percent=pct, phase="step-%d" % i, message="working")
        rep.finish(phase="done", message="complete")

    handle = run_async_command(cid, _three_step, reporter=reporter)

    failures = []

    # Immediate ack, correlated, before the work is guaranteed done.
    if handle.ack.get("type") != POWERTOOL_ACK:
        failures.append("ack type should be POWERTOOL_ACK")
    if handle.ack.get("command_id") != cid:
        failures.append("ack must carry the command_id correlation")
    if handle.ack.get("accepted") is not True:
        failures.append("ack should report accepted=True")

    handle.thread.join(timeout=5)
    if handle.thread.is_alive():
        failures.append("worker thread did not finish")

    if not frames:
        failures.append("no POWERTOOL_STATUS frames emitted")
    else:
        if frames[0].get("percent") != 0:
            failures.append("first frame should be 0 percent (start)")
        if frames[-1].get("percent") != 100:
            failures.append("final frame should be 100 percent")
        progress = [
            f for f in frames
            if isinstance(f.get("percent"), int) and 0 < f["percent"] < 100
        ]
        if len(progress) < 3:
            failures.append("expected >= 3 intermediate progress frames, got %d" % len(progress))
        if any(f.get("command_id") != cid for f in frames):
            failures.append("every frame must carry the command_id correlation")
        if any(f.get("type") != POWERTOOL_STATUS for f in frames):
            failures.append("every progress frame must be POWERTOOL_STATUS")

    if failures:
        print("SELF-TEST FAILED:")
        for f in failures:
            print("  - " + f)
        sys.exit(1)

    print("PASS: immediate POWERTOOL_ACK returned, command_id correlated on ack")
    print("PASS: %d frames (start 0, 3 progress, final 100), all carry command_id" % len(frames))
    print("SELF-TEST OK: async command reports progress via POWERTOOL_STATUS off the HTTP tunnel")
    sys.exit(0)
