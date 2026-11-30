# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""
"When did the render actually start?" -- node-side measurement.

The backend stamps ``jobs.started_at`` when the worker CLAIMS a job and bills
``finished_at - started_at``. A claimed job may wait (up to
comfy_ready.JOB_READY_WAIT_S) for ComfyUI to finish booting before the prompt is
POSTed.

``mark_render_started`` is called at exactly ONE place: immediately after the
/prompt POST succeeds. The delay is measured on the MONOTONIC clock from the
moment the node received the claim, so clock skew cannot affect it. The one
result-POST function (jobs.fetch.poll_post_result) forwards it as
``render_start_delay_s``.

ADVISORY TELEMETRY ONLY: the value is node-asserted,
so the backend logs it and NEVER subtracts it from billing -- a node claiming a
large delay must not be able to zero out a job's quota charge.
"""

from __future__ import annotations

import threading
import time
from typing import Optional

__all__ = ["mark_claimed", "mark_render_started", "peek_render_start_delay", "pop_render_start_delay"]

_claimed_at: dict = {}
_delays: dict = {}
_lock = threading.Lock()
_MAX_ENTRIES = 512


def _trim(d: dict) -> None:
    if len(d) > _MAX_ENTRIES:
        for k in list(d)[: _MAX_ENTRIES // 2]:
            d.pop(k, None)


def mark_claimed(job_id: str, now: Optional[float] = None) -> None:
    with _lock:
        _claimed_at[str(job_id)] = time.monotonic() if now is None else now
        _trim(_claimed_at)


def mark_render_started(job_id: str, now: Optional[float] = None) -> Optional[float]:
    """Record that the prompt was POSTed; returns the pre-render delay (s)."""
    now = time.monotonic() if now is None else now
    with _lock:
        t0 = _claimed_at.pop(str(job_id), None)
        if t0 is None:
            return None
        delay = max(0.0, now - t0)
        _delays[str(job_id)] = delay
        _trim(_delays)
        return delay


def peek_render_start_delay(job_id: str) -> Optional[float]:
    with _lock:
        return _delays.get(str(job_id))


def pop_render_start_delay(job_id: str) -> Optional[float]:
    with _lock:
        _claimed_at.pop(str(job_id), None)
        return _delays.pop(str(job_id), None)
