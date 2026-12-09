"""v11.13 (plan 2026-12-08-otis-v11-13-refilter-v10-previews, PD-01..PD-04): the exact analysis
thumbnails that V10 measured, kept in the run's own checkpoint DB.

Refilter reads them back (read-only connection) so V10 can recompute its pixel measurements
and conclusions without decoding sources. Only measurement inputs are stored, never
conclusions. A missing, corrupt or evicted entry simply means "not available".
"""
from __future__ import annotations

from hashlib import sha256
import json
import sqlite3

from .transactions import atomic_write

TABLE = "v10_preview_v1"
MAX_BYTES = 256 * 1024 * 1024
MAX_PNG_BYTES = 4_000_000


def preview_key(row):
    """SHA-256 of the full source family digest (primary + companions), or None."""
    from ..culling.variants import family_digest
    digest = family_digest(row)
    if digest is None:
        return None
    return sha256(json.dumps(digest).encode("utf-8")).hexdigest()


class V10PreviewStore:
    def __init__(self, connection, *, create: bool, max_bytes: int = MAX_BYTES):
        self.db = connection
        self.max_bytes = max(0, int(max_bytes))
        if connection is None or not create:
            return
        with atomic_write(self.db):
            self.db.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE}(
                source_key TEXT PRIMARY KEY, png BLOB NOT NULL, png_sha256 TEXT NOT NULL,
                bytes INTEGER NOT NULL, written INTEGER NOT NULL)""")

    def get(self, key):
        if self.db is None or not key:
            return None
        try:
            row = self.db.execute(f"SELECT png, png_sha256, bytes FROM {TABLE} WHERE source_key=?",
                                  (key,)).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        data, digest, size = row
        if (not isinstance(data, bytes) or size != len(data) or size > MAX_PNG_BYTES
                or sha256(data).hexdigest() != digest):
            return None
        return data

    def put_many(self, entries):
        """Store {key: png} in one transaction, then trim the oldest rows above max_bytes."""
        items = [(k, v) for k, v in entries.items()
                 if k and isinstance(v, bytes) and 0 < len(v) <= MAX_PNG_BYTES]
        stats = dict(stored=0, bytes=0, evicted=0)
        if self.db is None or not items:
            return stats
        with atomic_write(self.db):
            start = self.db.execute(f"SELECT COALESCE(MAX(written), 0) FROM {TABLE}").fetchone()[0]
            self.db.executemany(
                f"INSERT OR REPLACE INTO {TABLE} VALUES(?,?,?,?,?)",
                [(k, v, sha256(v).hexdigest(), len(v), start + i) for i, (k, v) in enumerate(items, 1)])
            total = self.db.execute(f"SELECT COALESCE(SUM(bytes), 0) FROM {TABLE}").fetchone()[0]
            if total > self.max_bytes:
                for key, size in self.db.execute(
                        f"SELECT source_key, bytes FROM {TABLE} ORDER BY written, source_key").fetchall():
                    if total <= self.max_bytes:
                        break
                    self.db.execute(f"DELETE FROM {TABLE} WHERE source_key=?", (key,))
                    total -= size
                    stats["evicted"] += 1
        stats.update(stored=len(items), bytes=sum(len(v) for _, v in items))
        return stats
