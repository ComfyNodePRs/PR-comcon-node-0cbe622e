# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""Optional dependency probes — websocket-client + httpx.

Single canonical home for the runtime decision of whether the websocket
and httpx libraries are available. Other modules import either the public
constants (`WS_BACKEND`, `HTTP_BACKEND`) or the lazy accessor functions
(`get_websocket_client_module()`, `get_httpx_module()`).

The probes run at import time. When this module is imported (transitively
via core/__init__.py or directly) the import is attempted exactly once;
subsequent imports of `core.backends` reuse the cached module objects.

These are kept out of `core/config.py` so that the config file is purely about
config I/O and data-dir migration. The missing-websocket-client report lives
in connection/websocket.ws_loop (one diag line + MISSING_DEPENDENCY, once).
"""

from __future__ import annotations



__all__ = [
    "WS_BACKEND",
    "HTTP_BACKEND",
    "get_websocket_client_module",
    "get_httpx_module",
]


# ---------------------------------------------------------------------------
# websocket-client probe
# ---------------------------------------------------------------------------

try:
    import websocket as _websocket_client
    WS_BACKEND = "websocket-client"
except ImportError:
    _websocket_client = None
    WS_BACKEND = "none"
    # No log here. connection/websocket.ws_loop is the
    # ONE place that reports the missing package (diag + MISSING_DEPENDENCY).


# ---------------------------------------------------------------------------
# httpx probe
# ---------------------------------------------------------------------------

try:
    import httpx as _httpx
    HTTP_BACKEND = "httpx"
except ImportError:
    _httpx = None
    HTTP_BACKEND = "urllib"


# ---------------------------------------------------------------------------
# Accessor functions — return the cached module or None
# ---------------------------------------------------------------------------


def get_websocket_client_module():
    """Return the websocket-client module, or None if unavailable."""
    return _websocket_client


def get_httpx_module():
    """Return the httpx module, or None if unavailable."""
    return _httpx
