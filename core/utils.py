# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""Comcon helper functions — port detection, tier, queue drains, controller-node parse.

Functions that read or mutate global state defer to the `state` module via
`from . import state` and `state.X = value`. (Python's `global` keyword
cannot cross modules.) This is the canonical mutation pattern used through
the rest of the package.
"""

import queue
from typing import Optional

from . import state
from .config import load_config


__all__ = [
    "get_comfyui_port",
    "set_cached_tier",
    "get_tier",
    "get_cloud_email",
    "get_pending_load",
    "get_all_pending_loads",
    "clear_embed_queue",
    "get_all_pending_embeds",
    "build_os_name",
    "build_cpu_model",
    "get_total_ram_mb",
]


def _read_linux_distro() -> str:
    """Return /etc/os-release NAME field (e.g. "Ubuntu", "Fedora Linux",
    "Arch Linux"), or "" if the file is missing/unreadable. Standard since
    2012 (systemd) — covers every modern Linux distribution."""
    try:
        with open("/etc/os-release", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("NAME="):
                    val = line.split("=", 1)[1].strip()
                    if val.startswith('"') and val.endswith('"'):
                        val = val[1:-1]
                    elif val.startswith("'") and val.endswith("'"):
                        val = val[1:-1]
                    return val
    except (OSError, ValueError):
        pass
    return ""


def build_os_name() -> str:
    """Build the os_name string sent to the backend at worker registration.

    Format (consumed by frontend ``shortOsLabel``, keep in sync):

      Linux:    "Linux <Distro Pretty Name> <kernel release>"
                e.g. "Linux Ubuntu 6.17.0-29-generic"
                Fallback "Linux <kernel release>" if /etc/os-release is missing.
      Windows:  "Windows <release>"  e.g. "Windows 11"
      Darwin:   "Darwin <release>"   e.g. "Darwin 23.5.0"  (frontend maps major→codename)
    """
    import platform
    sys_name = platform.system()
    release = platform.release()
    if sys_name == "Linux":
        distro = _read_linux_distro()
        if distro:
            return f"Linux {distro} {release}".strip()
        return f"Linux {release}".strip()
    return f"{sys_name} {release}".strip()


def build_cpu_model() -> str:
    """Best-effort CPU model string for read-only display in the admin worker
    view. Additive telemetry only.

    Linux:    /proc/cpuinfo "model name" (e.g. "AMD Ryzen 9 7900X 12-Core Processor")
    Windows:  PROCESSOR_IDENTIFIER env var (set by the OS on every machine)
    Other:    platform.processor()

    Returns "" if nothing can be determined — the backend renders an empty
    value as "unknown", exactly like a worker that never reports it.
    """
    import platform
    sys_name = platform.system()
    try:
        if sys_name == "Linux":
            with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.lower().startswith("model name"):
                        return line.split(":", 1)[1].strip()
        elif sys_name == "Windows":
            import os as _os
            ident = _os.environ.get("PROCESSOR_IDENTIFIER", "").strip()
            if ident:
                return ident
    except (OSError, ValueError, IndexError):
        pass
    try:
        return (platform.processor() or "").strip()
    except Exception:
        return ""


def get_total_ram_mb() -> Optional[int]:
    """Best-effort total physical RAM in megabytes.

    Linux:    /proc/meminfo MemTotal (kB → MB)
    POSIX:    os.sysconf(SC_PAGE_SIZE * SC_PHYS_PAGES) fallback
    Windows:  GlobalMemoryStatusEx via ctypes

    Returns None when it cannot be determined; the backend stores NULL and the
    admin view shows "unknown", graceful for workers that do not report it.
    """
    import platform
    sys_name = platform.system()
    try:
        if sys_name == "Linux":
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        kb = int(line.split()[1])
                        return kb // 1024
        elif sys_name == "Windows":
            import ctypes

            class _MemStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemStatusEx()
            stat.dwLength = ctypes.sizeof(_MemStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return int(stat.ullTotalPhys // (1024 * 1024))
    except (OSError, ValueError, IndexError, AttributeError):
        pass
    try:
        import os as _os
        return int(
            _os.sysconf("SC_PAGE_SIZE") * _os.sysconf("SC_PHYS_PAGES") // (1024 * 1024)
        )
    except (ValueError, OSError, AttributeError):
        return None


def _configured_comfyui_port() -> Optional[int]:
    """The port ComfyUI was TOLD to listen on, readable before it binds.

    ComfyUI parses its CLI into ``comfy.cli_args.args`` before any custom node is
    imported, while ``PromptServer.instance.port`` only exists once
    ``start_multi_address`` has bound the socket. On a non-8188 install (ComfyUI
    Desktop uses 8000) a probe taken before the bind would otherwise fall back to
    8188 and wait on the wrong port.
    """
    try:
        from comfy.cli_args import args as _cli_args  # ComfyUI, in-process
        port = getattr(_cli_args, "port", None)
        if port:
            return int(port)
    except Exception as exc:
        state.diag.debug("[Comcon] comfy.cli_args port unavailable: %s", exc)
    try:
        import sys as _sys
        argv = list(_sys.argv or [])
        for i, tok in enumerate(argv):
            if tok == "--port" and i + 1 < len(argv):
                return int(argv[i + 1])
            if isinstance(tok, str) and tok.startswith("--port="):
                return int(tok.split("=", 1)[1])
    except (TypeError, ValueError):
        pass
    return None


def get_comfyui_port() -> int:
    """THE local ComfyUI port (SSOT). Bound port once known, else the configured
    one, else 8188. Only the bound port is cached."""
    if state.comfyui_port is not None:
        return state.comfyui_port
    try:
        from server import PromptServer
        port = PromptServer.instance.port
        state.comfyui_port = int(port)
        state.diag.debug("[Comcon] Detected ComfyUI port: %d", state.comfyui_port)
        return state.comfyui_port
    except Exception as exc:
        state.diag.debug("[Comcon] ComfyUI not bound yet (%s); using configured port", exc)
    return _configured_comfyui_port() or 8188


def set_cached_tier(tier: str) -> None:
    """
    Cache the tier received from the last successful server auth/status response.

    Call this from transport.py whenever the server confirms the user's tier
    (e.g. on WebSocket HELLO/AUTH message or /comcon/status response).
    """
    with state._cached_tier_lock:
        state._cached_tier = tier


def get_tier() -> str:
    """Return the tier the server last confirmed (kept while disconnected), else 'free'."""
    # 1. Return cached tier if we have ever successfully heard from the server.
    with state._cached_tier_lock:
        cached = state._cached_tier
    if cached is not None:
        return cached

    # 2. No server confirmation yet: 'free' until the handshake calls
    # set_cached_tier().
    return "free"


def get_cloud_email() -> str:
    """Return the logged-in user e-mail from config, or empty string."""
    return load_config().get("user_email", "")


def get_pending_load() -> Optional[str]:
    """Pop one pending LOAD_WORKFLOW payload from the queue, or None."""
    try:
        return state.pending_load_queue.get_nowait()
    except queue.Empty:
        return None


def get_all_pending_loads() -> list:
    """Drain all pending commands from the queue. Returns a list (may be empty)."""
    items = []
    while True:
        try:
            items.append(state.pending_load_queue.get_nowait())
        except queue.Empty:
            break
    return items


def clear_embed_queue() -> int:
    """Drain and discard all pending embed commands. Returns the number of items discarded."""
    count = 0
    while True:
        try:
            state.pending_embed_queue.get_nowait()
            count += 1
        except queue.Empty:
            break
    return count


def get_all_pending_embeds() -> list:
    """Drain all pending embed commands (EMBED_MODE + LOAD_WORKFLOW for iframe). Returns a list."""
    items = []
    while True:
        try:
            items.append(state.pending_embed_queue.get_nowait())
        except queue.Empty:
            break
    return items
