# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""HMAC-SHA256 signed return_to token utilities for node OAuth.

The signed-token flow lets the backend accept any return_to URL (including
Docker bridge IPs, LAN addresses, cloud VMs, etc.) without maintaining an
allowlist of every possible host. Only a node with a legitimate registered
worker_token can produce a valid signature.

Token format (before base64url):
    "{nonce}:{timestamp}:{sig_hex}"

where:
    nonce       = os.urandom(16).hex()  — 32 hex chars, replay prevention
    timestamp   = Unix seconds as decimal string
    sig_hex     = first 16 bytes of HMAC-SHA256(worker_token,
                  "{provider}:{nonce}:{timestamp}:{return_to}"), hex-encoded
                  (32 hex chars)

The outer base64url encoding strips padding ("=") for clean URL embedding.
Tokens expire after 5 minutes (max_age_seconds=300).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time


def generate_rt_token(worker_token: str, provider: str, return_to: str) -> str:
    """Sign a return_to URL and return a compact base64url token.

    Args:
        worker_token: The node's registered worker identity token.
        provider:     OAuth provider ("google" or "github").
        return_to:    The full callback URL the backend should redirect to.

    Returns:
        A base64url-encoded token (no padding) embedding nonce, timestamp,
        and HMAC-SHA256 signature.
    """
    nonce = os.urandom(16).hex()
    ts = str(int(time.time()))
    msg = f"{provider}:{nonce}:{ts}:{return_to}".encode("utf-8")
    sig_hex = hmac.new(
        worker_token.encode("utf-8"), msg, hashlib.sha256
    ).hexdigest()[:32]
    raw = f"{nonce}:{ts}:{sig_hex}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def verify_rt_token(
    token: str,
    worker_token: str,
    provider: str,
    return_to: str,
    max_age_seconds: int = 300,
) -> bool:
    """Verify a signed return_to token.

    Args:
        token:           Token produced by generate_rt_token.
        worker_token:    The same worker identity token used to sign.
        provider:        OAuth provider ("google" or "github").
        return_to:       The return_to URL to verify against.
        max_age_seconds: Maximum token age in seconds (default: 300 = 5 min).

    Returns:
        True if the signature is valid, the token is not expired, and the
        return_to URL matches. False on any verification failure.
    """
    try:
        padding = 4 - len(token) % 4
        raw = base64.urlsafe_b64decode(token + "=" * padding).decode("utf-8")
        parts = raw.split(":", 2)
        if len(parts) != 3:
            return False
        nonce, ts_str, sig_received = parts
        ts = int(ts_str)
        if abs(time.time() - ts) > max_age_seconds:
            return False
        msg = f"{provider}:{nonce}:{ts_str}:{return_to}".encode("utf-8")
        sig_expected = hmac.new(
            worker_token.encode("utf-8"), msg, hashlib.sha256
        ).hexdigest()[:32]
        return hmac.compare_digest(sig_received, sig_expected)
    except Exception:
        return False
