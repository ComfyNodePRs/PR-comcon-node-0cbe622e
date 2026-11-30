# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""Comcon session execution statistics — collected for telemetry.

Tracked: generation times, error counts (categorized), peak VRAM, workflow
node-count distribution. All accessors are thread-safe and never raise.
"""

import threading

from .state import diag


def _counting() -> bool:
    """These stats exist only for telemetry, so they
    are recorded only while telemetry is effectively on (the sender's own
    reader, core.config.telemetry_effectively_enabled)."""
    from .config import telemetry_effectively_enabled
    try:
        return telemetry_effectively_enabled()
    except Exception as exc:  # unreadable config -> do not collect
        diag.debug("[Comcon] telemetry state unreadable; not counting: %s", exc)
        return False


__all__ = [
    "record_generation_time",
    "record_error",
    "record_workflow_node_count",
    "update_peak_vram",
    "get_session_stats",
    "reset_session_stats",
]


_session_stats_lock = threading.Lock()
_session_stats: dict = {
    "generation_times": [],      # list of float seconds
    "error_count": 0,
    "error_types": {},           # { "oom": 2, "missing_node": 1, ... }
    "peak_vram_mb": 0,
    "workflow_node_counts": [],  # list of int
}


def record_generation_time(duration_s: float) -> None:
    """Record the duration of one generation for telemetry averaging."""
    if not _counting():
        return
    try:
        with _session_stats_lock:
            _session_stats["generation_times"].append(duration_s)
    except Exception as exc:
        diag.debug("[Comcon] record_generation_time failed: %s", exc)


def record_error(error_message: str) -> None:
    """Increment error count and categorize the error type."""
    if not _counting():
        return
    try:
        category = _categorize_error(error_message)
        with _session_stats_lock:
            _session_stats["error_count"] += 1
            _session_stats["error_types"][category] = (
                _session_stats["error_types"].get(category, 0) + 1
            )
    except Exception as exc:
        diag.debug("[Comcon] record_error failed: %s", exc)


def record_workflow_node_count(count: int) -> None:
    """Record the number of nodes in a workflow execution."""
    if not _counting():
        return
    try:
        with _session_stats_lock:
            _session_stats["workflow_node_counts"].append(count)
    except Exception as exc:
        diag.debug("[Comcon] record_workflow_node_count failed: %s", exc)


def update_peak_vram() -> None:
    """Poll current GPU VRAM usage and update peak if higher."""
    if not _counting():
        return
    try:
        import torch
        if torch.cuda.is_available():
            used_mb = round(torch.cuda.memory_allocated(0) / (1024 * 1024))
            with _session_stats_lock:
                if used_mb > _session_stats["peak_vram_mb"]:
                    _session_stats["peak_vram_mb"] = used_mb
    except Exception as exc:
        diag.debug("[Comcon] update_peak_vram failed: %s", exc)


def get_session_stats() -> dict:
    """Return a snapshot of session stats for telemetry payload."""
    try:
        with _session_stats_lock:
            times = list(_session_stats["generation_times"])
            error_count = _session_stats["error_count"]
            error_types = dict(_session_stats["error_types"])
            peak_vram = _session_stats["peak_vram_mb"]
            node_counts = list(_session_stats["workflow_node_counts"])
        return {
            "avg_generation_time_s": round(sum(times) / len(times), 2) if times else 0.0,
            "error_count": error_count,
            "error_types": error_types,
            "peak_vram_mb": peak_vram,
            "workflow_complexity_avg": round(sum(node_counts) / len(node_counts), 1) if node_counts else 0.0,
        }
    except Exception as exc:
        diag.debug("[Comcon] get_session_stats failed -- returning empty snapshot: %s", exc)
        return {
            "avg_generation_time_s": 0.0,
            "error_count": 0,
            "error_types": {},
            "peak_vram_mb": 0,
            "workflow_complexity_avg": 0.0,
        }


def reset_session_stats() -> None:
    """Reset session stats after a telemetry flush."""
    try:
        with _session_stats_lock:
            _session_stats["generation_times"].clear()
            _session_stats["error_count"] = 0
            _session_stats["error_types"].clear()
            _session_stats["peak_vram_mb"] = 0
            _session_stats["workflow_node_counts"].clear()
    except Exception as exc:
        diag.debug("[Comcon] reset_session_stats failed: %s", exc)


def _categorize_error(msg: str) -> str:
    """Categorize an error message into a known type. Never raises."""
    try:
        lower = msg.lower()
        if "cuda out of memory" in lower or "out of memory" in lower or "oom" in lower:
            return "oom"
        if "not found" in lower or "missing" in lower or "no module" in lower:
            return "missing_node"
        if "invalid" in lower or "validation" in lower or "mismatch" in lower:
            return "invalid_workflow"
        if "timeout" in lower or "timed out" in lower:
            return "timeout"
        return "unknown"
    except Exception as exc:
        diag.debug("[Comcon] _categorize_error failed: %s", exc)
        return "unknown"
