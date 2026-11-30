# SPDX-License-Identifier: GPL-3.0-or-later
"""What this worker reports about Windows
Application Control (Smart App Control) blocks, via the EXISTING WORKER_HELLO.

Sources (all read-only, all cheap):
  * comfyui    -- the supervisor's record of blocks that killed EARLIER launches
                  (comcon_app_control.json), consumed once per process.
  * custom_node -- this process's own log: a root-logger handler sees every
                  "Cannot import ... custom node" traceback from here on, and
                  ComfyUI's in-memory log buffer covers nodes imported before us.
  * sac_state  -- HKLM ...\\CI\\Policy VerifiedAndReputablePolicyState, read once.

The parser is the ONE in comcon-node/runtime/app_control.py (shared with supervisor.py).
Never raises; a failure here costs the label, never the worker.
"""
from __future__ import annotations

import logging
import os
import sys
import threading

from ..runtime import app_control as _ac

_lock = threading.Lock()
_blocks: dict = {}              # lower(file) -> block dict, insertion-ordered
_sac_state: "str | None" = None
_sac_read = False
_record_consumed = False
_handler_installed = False


def _install_roots() -> list:
    """Directories whose prefix is stripped from a reported path: the ComfyUI
    install (cwd) and the Python environment's parent (Easy-Install keeps
    python_embeded next to ComfyUI). A path outside both reports its file name.
    ONE implementation, shared with the supervisor: app_control.install_roots."""
    return _ac.install_roots(os.getcwd(), sys.executable)


def display_path(path: str, roots: "list | None" = None) -> str:
    """`path` relative to the ComfyUI install, or "" when it lies outside it
    (the one implementation is app_control.display_path)."""
    return _ac.display_path(path, roots if roots is not None else _install_roots())


def _add(blocks: list) -> None:
    with _lock:
        for b in blocks:
            key = str(b.get("file", "")).lower()
            if key and key not in _blocks and len(_blocks) < _ac.MAX_BLOCKS:
                _blocks[key] = dict(b, path=display_path(b.get("path", "")))


def note_text(text: str, scope: str = _ac.SCOPE_CUSTOM_NODE) -> None:
    try:
        _add(_ac.find_blocks(text, scope))
    except Exception as exc:  # pragma: no cover - defensive
        logging.getLogger("comcon_node.app_control").debug("[Comcon] app-control scan failed: %s", exc)


class _BlockHandler(logging.Handler):
    """Sees WARNING+ records; a regex on the text, nothing else."""

    def emit(self, record):  # noqa: D401
        try:
            if record.levelno < logging.WARNING:
                return
            text = record.getMessage()
            if record.exc_info and not record.exc_text:
                text += "\n" + logging.Formatter().formatException(record.exc_info)
            elif record.exc_text:
                text += "\n" + record.exc_text
            if "4551" in text or "Application Control" in text or "c0e90002" in text.lower():
                note_text(text)
        except Exception:
            # A handler must never raise into the logging call; the stdlib
            # reports it on stderr (logging.raiseExceptions) -- not silent.
            self.handleError(record)


def install_log_hook() -> bool:
    """Attach ONE _BlockHandler to the root logger (ComfyUI's own "Cannot
    import ... custom node" tracebacks) AND to every comcon logger configured
    by core.console: those loggers do not
    propagate to root, so a block reported by our own code would otherwise be
    invisible to this hook."""
    global _handler_installed
    if _handler_installed:
        return False
    handler = _BlockHandler(level=logging.WARNING)
    logging.getLogger().addHandler(handler)
    try:
        from . import console as _console
        names = set(_console.configured_logger_names()) | {_console.PKG_LOGGER}
    except Exception:  # pragma: no cover - defensive
        names = {"comcon_node"}
    for name in sorted(names):
        lg = logging.getLogger(name)
        if handler not in lg.handlers:
            lg.addHandler(handler)
    _handler_installed = True
    return True


def _scan_comfy_log_buffer() -> None:
    """ComfyUI's app.logger keeps recent lines in memory (get_logs)."""
    mod = sys.modules.get("app.logger")
    get_logs = getattr(mod, "get_logs", None) if mod else None
    if not callable(get_logs):
        return
    try:
        entries = list(get_logs() or [])
    except Exception:
        return
    text = "\n".join(str(e.get("m", "")) if isinstance(e, dict) else str(e) for e in entries)
    note_text(text)


def hello_field(data_dir: str, sac_reader=None, os_name=None) -> "dict | None":
    """The WORKER_HELLO `app_control` value, or None when there is nothing to
    say (not Windows / unknown SAC state AND no block)."""
    global _sac_state, _sac_read, _record_consumed
    try:
        if not _record_consumed:
            _record_consumed = True
            _add(_ac.consume_record(data_dir))
        if not _sac_read:
            _sac_read = True
            _sac_state = _ac.read_sac_state(reader=sac_reader, os_name=os_name)
        _scan_comfy_log_buffer()
        with _lock:
            blocks = list(_blocks.values())
    except Exception as exc:
        logging.getLogger("comcon_node.app_control").debug("[Comcon] app-control report failed: %s", exc)
        return None
    missing = _missing_paths_fact()
    boot = _boot_autostart_fact()
    if not blocks and _sac_state is None and missing is None and boot is None:
        return None
    out = {"sac_state": _sac_state, "blocks": blocks}
    if missing is not None:
        out["missing_paths"] = missing
    if boot is not None:
        out["boot_autostart"] = boot
    return out


def _boot_autostart_fact() -> "dict | None":
    """The login entry that starts ComfyUI after a reboot
    (core/boot_autostart.hello_fact), for the dashboard switch. Never raises."""
    try:
        from . import boot_autostart as _ba
        from .config import load_config
        return _ba.hello_fact(load_config())
    except Exception as exc:
        logging.getLogger("comcon_node.app_control").debug("[Comcon] login-entry fact failed: %s", exc)
        return None


def _missing_paths_fact(modules=None) -> "dict | None":
    """Custom-node folders / model roots this ComfyUI
    uses that are not there (a drive not mounted). THE fact the dashboard note and
    the backend registry guard read (workers.app_control.missing_paths)."""
    import sys as _sys
    mods = _sys.modules if modules is None else modules
    base = getattr(mods.get("folder_paths"), "base_path", None)
    if not base:
        return None
    try:
        from . import drive_wait as _dw
        args = getattr(mods.get("comfy.cli_args"), "args", None)
        extra = [p for grp in (getattr(args, "extra_model_paths_config", None) or []) for p in (grp or [])]
        return _dw.hello_fact(base, extra)
    except Exception as exc:
        logging.getLogger("comcon_node.app_control").debug("[Comcon] missing-paths fact skipped: %s", exc)
        return None


def _reset_for_tests() -> None:
    global _sac_state, _sac_read, _record_consumed
    with _lock:
        _blocks.clear()
    _sac_state, _sac_read, _record_consumed = None, False, False
