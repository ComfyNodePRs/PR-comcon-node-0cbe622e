# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""Cheap startup self-checks of the install itself. Diagnostics only:
nothing here prints to ComfyUI's console or changes behaviour.

* Version parity: core/state.py COMCON_VERSION and
  pyproject.toml's [project] version are bumped together on every release. If
  they disagree, an update was interrupted part-way (ComfyUI-Manager git pull
  cut off, a hand copy of some files): a diag WARNING, and the WORKER_HELLO
  carries ``partial_update: true`` so the backend can see it.
* Long data dir: Windows paths over 260 characters fail
  unless long paths are enabled; a data dir over DATA_DIR_WARN_CHARS leaves
  little room for the files under it. A diag WARNING, once.
"""
from __future__ import annotations

import os
import re

from .state import COMCON_VERSION, diag

DATA_DIR_WARN_CHARS = 200
_PKG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\]]+)\]\s*$")
_VERSION_RE = re.compile(r"""^\s*version\s*=\s*["'](?P<v>[^"']+)["']\s*$""")


def pyproject_version(pkg_dir: str = _PKG_DIR) -> "str | None":
    """[project] version from pyproject.toml (no tomllib: Python 3.10)."""
    try:
        with open(os.path.join(pkg_dir, "pyproject.toml"), "r", encoding="utf-8") as fh:
            section = None
            for line in fh:
                m = _SECTION_RE.match(line)
                if m:
                    section = m.group("name").strip()
                    continue
                if section == "project":
                    m = _VERSION_RE.match(line)
                    if m:
                        return m.group("v").strip()
    except OSError:
        return None
    return None


def version_parity(pkg_dir: str = _PKG_DIR, running: str = COMCON_VERSION) -> "tuple[bool, str | None]":
    """(consistent, pyproject_version). An unreadable pyproject.toml is not a
    mismatch (a wheel / vendored copy may not ship it)."""
    pv = pyproject_version(pkg_dir)
    return (pv is None or pv == running), pv


def long_data_dir(data_dir: str, limit: int = DATA_DIR_WARN_CHARS) -> bool:
    return len(data_dir or "") > limit


def run_startup_checks(state_mod=None, data_dir: "str | None" = None,
                       pkg_dir: str = _PKG_DIR) -> dict:
    """Run both checks; set ``state.partial_update``. Never raises."""
    out = {"partial_update": False, "long_data_dir": False}
    try:
        ok, pv = version_parity(pkg_dir)
        if not ok:
            out["partial_update"] = True
            diag.warning(
                "[Comcon] Incomplete update: comcon-node code says %s but pyproject.toml "
                "says %s. Update comcon-node again (or reinstall it) and restart ComfyUI.",
                COMCON_VERSION, pv,
            )
        if state_mod is not None:
            state_mod.partial_update = out["partial_update"]
    except Exception as exc:  # pragma: no cover - defensive
        diag.warning("[Comcon] version parity check failed: %s", exc)
    try:
        if data_dir is None:
            from .config import get_data_dir
            data_dir = get_data_dir()
        if long_data_dir(data_dir):
            out["long_data_dir"] = True
            diag.warning(
                "[Comcon] The Comcon data folder path is %d characters long (%s); Windows "
                "refuses paths over 260 characters unless long paths are enabled.",
                len(data_dir), data_dir,
            )
    except Exception as exc:  # pragma: no cover - defensive
        diag.warning("[Comcon] data-dir length check failed: %s", exc)
    return out
