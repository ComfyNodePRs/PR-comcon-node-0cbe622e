# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""Core runtime concerns: config, state, stats, utils.

Internal organization of the shared node runtime. External
code may continue to import from `comcon_node.shared` (backward-compatible
re-export shim) or — preferred — directly from `comcon_node.core.{module}`.

Module responsibilities:
- state   — global runtime state (ws_instance, queues, locks, constants),
            plus the two foundational accessors ws_send + is_connected.
- config  — config file I/O (load/save), data-dir migration, optional
            dependency probes (websocket-client, httpx).
- stats   — session execution statistics (telemetry).
- utils   — helper functions that read/write state but don't fit the above
            (port detection, tier lookup, queue drains, controller-node parse).
"""
