# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Comcon contributors
"""IMAGE_DELETE idempotency ledger.

The backend's delete queue re-sends a row whose IMAGE_DELETE_RESULT never
arrived (a WS flap ate the ack). If the node already trashed that file and
ComfyUI has since re-issued the same filename to a NEW output (its SaveImage
counter is max(existing)+1, so deleting the latest output frees the name), the
resend would trash the new file: the ``expect_mtime_max`` bound (finish time +
slack) does not exclude a file written inside the slack window.

So the node remembers every ``image_id`` it trashed (local SQLite, survives a
restart) and answers a resend of a settled id ``already_gone`` WITHOUT touching
the filesystem. Rows older than RETENTION_DAYS are pruned (the backend closes a
row after at most MAX_SENDS sends / MAX_ATTEMPTS backoffs, hours not weeks).
Every helper fails open to "not settled" / no-op and logs: a broken
ledger degrades to the name+bound check, never blocks a delete.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import _db_lock, _get_conn, _now, diag

__all__ = ["was_trashed", "record_trashed", "RETENTION_DAYS"]

#: Settled ids kept this long (the backend retains settled rows 14 days).
RETENTION_DAYS = 30

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS image_deletes_settled ("
    " image_id TEXT PRIMARY KEY,"
    " settled_at TEXT NOT NULL)"
)


def was_trashed(image_id: str) -> bool:
    """True iff this node already trashed the file for ``image_id``."""
    if not image_id:
        return False
    try:
        with _db_lock:
            conn = _get_conn()
            try:
                conn.execute(_SCHEMA)
                row = conn.execute(
                    "SELECT 1 FROM image_deletes_settled WHERE image_id = ?", (image_id,),
                ).fetchone()
                return row is not None
            finally:
                conn.close()
    except Exception as exc:
        diag.warning("[Comcon-DB] image-delete ledger read failed for %s: %s", image_id, exc)
        return False


def record_trashed(image_id: str) -> None:
    """Remember that ``image_id``'s file was trashed; prune old ids."""
    if not image_id:
        return
    cutoff = (datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)).isoformat()
    try:
        with _db_lock:
            conn = _get_conn()
            try:
                with conn:
                    conn.execute(_SCHEMA)
                    conn.execute(
                        "INSERT OR REPLACE INTO image_deletes_settled (image_id, settled_at) "
                        "VALUES (?, ?)", (image_id, _now()),
                    )
                    conn.execute(
                        "DELETE FROM image_deletes_settled WHERE settled_at < ?", (cutoff,),
                    )
            finally:
                conn.close()
    except Exception as exc:
        diag.warning("[Comcon-DB] image-delete ledger write failed for %s: %s", image_id, exc)
