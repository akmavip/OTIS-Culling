"""Private per-face evidence, separate from all raw and grouping caches."""
from __future__ import annotations

from hashlib import sha256
import json
from time import time_ns
import numpy as np

from .transactions import atomic_write

MODEL_SHA = "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"
PREPROCESS = "sface-yunet-5point-bgr112-v1"
FALLBACK_PREPROCESS = "sface-yunet-5point-bgr112-jpeg-source-v1"
MAX_ROWS = 20000


def normalize_vector(vector):
    try:
        value = np.asarray(vector, dtype=np.float32).reshape(-1)
        norm = np.linalg.norm(value)
        if value.shape == (128,) and np.isfinite(value).all() and np.isfinite(norm) and norm > 1e-8:
            return value / norm
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def identity_key(source_sha, scope, face_id, box, *, model_sha=MODEL_SHA, preprocess=PREPROCESS):
    if not isinstance(source_sha, str) or len(source_sha) != 64 or not scope or not face_id:
        return None
    try:
        encoded = json.dumps([source_sha, model_sha, preprocess, scope, face_id, list(box)],
                             sort_keys=True, allow_nan=False, separators=(",", ":"))
    except (ValueError, TypeError):
        return None
    return sha256(encoded.encode()).hexdigest()


class IdentityCache:
    def __init__(self, connection, *, create=True):
        self.db = connection
        if not create:
            return
        with atomic_write(self.db):
            self.db.execute("""CREATE TABLE IF NOT EXISTS face_identity_v9_v1(
                cache_key TEXT PRIMARY KEY, vector BLOB NOT NULL, digest TEXT NOT NULL,
                last_access INTEGER NOT NULL)""")
            self.db.execute("CREATE INDEX IF NOT EXISTS face_identity_v9_v1_access "
                            "ON face_identity_v9_v1(last_access, cache_key)")

    def get(self, key):
        if not key:
            return None
        row = self.db.execute("SELECT vector,digest FROM face_identity_v9_v1 WHERE cache_key=?", (key,)).fetchone()
        if row is None or len(row[0]) != 512 or sha256(row[0]).hexdigest() != row[1]:
            return None
        return normalize_vector(np.frombuffer(row[0], dtype="<f4"))

    def put_many(self, entries):
        rows = []
        for key, vector in entries.items():
            v = normalize_vector(vector)
            if key and v is not None:
                raw = v.astype("<f4").tobytes()
                rows.append((key, raw, sha256(raw).hexdigest(), time_ns()))
        if not rows:
            return
        with atomic_write(self.db):
            self.db.executemany("INSERT OR REPLACE INTO face_identity_v9_v1 VALUES(?,?,?,?)", rows)
            count = self.db.execute("SELECT count(*) FROM face_identity_v9_v1").fetchone()[0]
            if count > MAX_ROWS:
                self.db.execute("DELETE FROM face_identity_v9_v1 WHERE cache_key IN "
                                "(SELECT cache_key FROM face_identity_v9_v1 ORDER BY last_access,cache_key LIMIT ?)",
                                (count - MAX_ROWS,))
