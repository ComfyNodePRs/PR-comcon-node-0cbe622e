# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""Comcon api package — local /comcon/* aiohttp endpoints.

Sub-modules:
- api.routes — register_routes() + private rate-limit / login / refresh
  helpers. Registers all HTTP routes on ComfyUI's built-in aiohttp
  server for workflow sync, status, project CRUD, run, upload, and auth.
"""

from .routes import register_routes


__all__ = ["register_routes"]
