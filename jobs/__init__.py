# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""Comcon jobs package — execution pipeline, metadata embedding, history fetch, sync queue.

Sub-modules:
- jobs.metadata — PNG tEXt chunk injection + KSampler param extraction
- jobs.fetch    — HTTP poll/post against /api/worker/job (claim + result)
- jobs.pipeline — execute_job + ComfyUI WS monitor + history-poll fallback
- jobs.sync     — background retry queue for un-delivered job results

Public surface: see __all__. Import directly from this package or from
sub-modules (`from comcon_node.jobs import execute_job` /
`from comcon_node.jobs.pipeline import execute_job`).
"""

from .metadata import (
    _inject_png_text_chunk,
    _inject_png_text_chunks,
    _extract_ksamplers,
    _embed_metadata_in_outputs,
)
from .fetch import poll_fetch_job, poll_post_result
from .pipeline import (
    apply_node_overrides,
    monitor_comfyui_ws,
    poll_history_for_completion,
    _chain_next_job,
    _monitored_job_thread,
    _split_prompt_for_nodes,
    execute_job,
    _job_monitor_semaphore,
)


__all__ = [
    # metadata
    "_inject_png_text_chunk",
    "_inject_png_text_chunks",
    "_extract_ksamplers",
    "_embed_metadata_in_outputs",
    # fetch
    "poll_fetch_job",
    "poll_post_result",
    # pipeline
    "apply_node_overrides",
    "monitor_comfyui_ws",
    "poll_history_for_completion",
    "_chain_next_job",
    "_monitored_job_thread",
    "_split_prompt_for_nodes",
    "execute_job",
    "_job_monitor_semaphore",
]
