"""Private, durable per-asset metrics for an explicitly requested analysis retry."""
from __future__ import annotations
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3

from .. import __version__
from ..core import PhotoAsset, PhotoDecision
from ..engine import PhotoAnalysis

_RETRY_PREFIXES = (
    "FACE_MODEL_ERROR", "MODEL_WORKER_", "MODEL_PROVIDER_UNAVAILABLE",
    "VARIANT_MODEL_UNAVAILABLE", "VARIANT_EVIDENCE_FAILED", "MODEL_EMBEDDING_FAILED",
    "MODEL_UNAVAILABLE", "IMAGE_READ_FAILED", "METRICS_CACHE_STALE_REANALYZE",
)
_OBSERVATION_MAX_ROWS = 10_000
_OBSERVATION_MAX_BYTES = 512 * 1024 * 1024
_OBSERVATION_KEY = re.compile("[0-9a-f]{64}")
_OBSERVATIONS = "raw_observations_v1"
_PENDING_OBSERVATIONS = "pending_raw_observations"
_OBSERVATION_COLUMNS = "observation_key,payload,payload_sha256,payload_bytes,last_access"
_OBSERVATION_SCHEMA = """(
    observation_key TEXT PRIMARY KEY, payload BLOB NOT NULL,
    payload_sha256 TEXT NOT NULL, payload_bytes INTEGER NOT NULL,
    last_access INTEGER NOT NULL)"""


def retryable_analysis(record: PhotoAnalysis) -> bool:
    return (record.status in {"FAILED", "UNREADABLE", "UNSUPPORTED"}
            or record.eye_status == "UNAVAILABLE") or any(
        message.startswith(_RETRY_PREFIXES) for message in record.diagnostics
    )


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":"))


def _encode(record):
    data = asdict(record)
    # Previews use the bounded thumbnail cache; never duplicate photo bytes here.
    data.pop("thumbnail_png")
    data["phash"] = record.phash.hex() if record.phash is not None else None
    data["asset"]["path"] = str(record.asset.path)
    data["asset"]["root"] = str(record.asset.root)
    data["asset"]["companions"] = [str(path) for path in record.asset.companions]
    data["decision"].pop("restored_override")  # Recovered from the review ledger at display time.
    data["decision"]["issues"] = sorted(record.decision.issues)
    return _json(data)


def _decode(payload):
    data = json.loads(payload)
    asset = data.pop("asset")
    asset["path"], asset["root"] = Path(asset["path"]), Path(asset["root"])
    asset["companions"] = tuple(Path(path) for path in asset["companions"])
    decision = data.pop("decision")
    decision["issues"] = set(decision["issues"])
    encoded_hash = data["phash"]
    data["phash"] = bytes.fromhex(encoded_hash) if encoded_hash is not None else None
    if data["phash"] is not None and len(data["phash"]) != 32:
        raise ValueError("PHASH256_LENGTH_MISMATCH")
    if data["color_signature"] is not None:
        data["color_signature"] = tuple(data["color_signature"])
    return PhotoAnalysis(PhotoAsset(**asset), PhotoDecision(**decision), **data)


class AnalysisCheckpointStore:
    """A connection owned by its calling worker, never a shared GUI connection."""
    def __init__(self, path: Path, source_root, raw_root, settings, provider_id: str, *,
                 measurement_signature=None, defer_observations=False):
        self._measurement_signature = measurement_signature
        self._observation_writer = _PENDING_OBSERVATIONS if defer_observations else _OBSERVATIONS
        path = Path(path).resolve()
        self.path = path  # v11.9: lets the analysis pool locate lane-profile.json beside it
        roots = [Path(root).resolve() if root is not None else None
                 for root in (source_root, raw_root)]
        if any(root is not None and path.is_relative_to(root) for root in roots):
            raise ValueError("CHECKPOINT_INSIDE_SOURCE")
        root_key = sha256(_json([os.path.normcase(str(root)) if root else None
                                for root in roots]).encode()).hexdigest()
        analysis_settings = asdict(settings)
        for key in ("destination_root", "output_keep_template", "output_reject_template",
                    "transfer_mode", "learn_preferences"):
            analysis_settings.pop(key, None)
        # An app version alone cannot identify legacy hash preprocessing. A new
        # algorithm namespace invalidates old metrics before any grouping/retry.
        context = {"schema": "otis-v2-face-group-rank-3", "app_version": __version__, "roots": root_key,
                   "phash_algorithm": "phash256-dct64x64-16x16-little-v1",
                   "settings": analysis_settings, "provider": provider_id}
        if getattr(settings, "workflow_version", 2) >= 3:
            from ..models.body_edge_mask import VERSION as BODY_EDGE_MASK_VERSION
            from ..models.variant_landmarks import model_identity
            context["variant_model"] = model_identity()
            context["hand_preprocess"] = "preview-only-v1"
            context["body_edge_mask_version"] = BODY_EDGE_MASK_VERSION
            from ..models.face_parsing import model_fingerprint, model_path
            from ..models.installed import file_identity
            from ..models.pilot_assets import pilot_identity
            parser_path = model_path()
            context["face_parser"] = file_identity(parser_path), model_fingerprint(parser_path)
            context["pilot_models"] = pilot_identity()
            if measurement_signature is not None:
                context["measurement_signature"] = measurement_signature
        self.key = sha256(_json(context).encode()).hexdigest()
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path, isolation_level=None, timeout=5)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")
        self.connection.execute("PRAGMA busy_timeout=5000")
        self.connection.execute("""CREATE TABLE IF NOT EXISTS checkpoint_contexts(
            root_key TEXT PRIMARY KEY, analysis_key TEXT NOT NULL)""")
        self.connection.execute("""CREATE TABLE IF NOT EXISTS analysis_checkpoints(
            analysis_key TEXT NOT NULL, asset_id TEXT NOT NULL, payload_json TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL, PRIMARY KEY(analysis_key, asset_id))""")
        self.connection.execute("""CREATE TABLE IF NOT EXISTS group_vectors(
            source_sha TEXT, model TEXT, vector BLOB NOT NULL, PRIMARY KEY(source_sha,model))""")
        self.connection.execute(f"CREATE TABLE IF NOT EXISTS {_OBSERVATIONS}{_OBSERVATION_SCHEMA}")
        self.connection.execute("""CREATE INDEX IF NOT EXISTS raw_observations_v1_access
            ON raw_observations_v1(last_access, observation_key)""")
        if defer_observations:
            self.connection.execute(f"CREATE TEMP TABLE {_PENDING_OBSERVATIONS}{_OBSERVATION_SCHEMA}")
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            old = self.connection.execute(
                "SELECT analysis_key FROM checkpoint_contexts WHERE root_key=?", (root_key,)
            ).fetchone()
            if old is not None and old[0] != self.key:
                self.connection.execute("DELETE FROM analysis_checkpoints WHERE analysis_key=?", old)
            self.connection.execute(
                "INSERT OR REPLACE INTO checkpoint_contexts VALUES (?,?)", (root_key, self.key))
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            self.connection.close()
            raise

    @property
    def raw_observations_configured(self):
        return self._measurement_signature is not None

    def get(self, asset_id):
        row = self.connection.execute(
            "SELECT payload_json,payload_sha256 FROM analysis_checkpoints "
            "WHERE analysis_key=? AND asset_id=?", (self.key, asset_id)).fetchone()
        if row is None or sha256(row[0].encode()).hexdigest() != row[1]:
            return None
        try:
            result = _decode(row[0])
            return result if result.asset.asset_id == asset_id else None
        except (ValueError, TypeError, KeyError):
            return None

    def put(self, record):
        payload = _encode(record)
        self.connection.execute(
            "INSERT OR REPLACE INTO analysis_checkpoints VALUES (?,?,?,?)",
            (self.key, record.asset.asset_id, payload, sha256(payload.encode()).hexdigest()))

    def get_observation(self, key, asset, fingerprints):
        """Read through the current raw schema and verified source family."""
        from .raw_observation import restore_raw_observation

        return restore_raw_observation(self._get_observation_payload(key), asset, fingerprints)

    def has_any_observation(self):
        """PR-03: read-only proof the observation store holds anything usable.

        Same eligibility filter as has_observation. Raises on SQL error:
        callers must treat unknown as "probe as before", never as empty.
        """
        row = self.connection.execute(
            "SELECT 1 FROM raw_observations_v1 "
            "WHERE payload_bytes<=? AND payload_bytes=length(payload) LIMIT 1",
            (_OBSERVATION_MAX_BYTES,),
        ).fetchone()
        return row is not None

    def has_observation(self, key):
        """v11.10 PD-04: read-only presence check; no decode, no LRU touch."""
        if not isinstance(key, str) or not _OBSERVATION_KEY.fullmatch(key):
            return False
        row = self.connection.execute(
            "SELECT 1 FROM raw_observations_v1 "
            "WHERE observation_key=? AND payload_bytes<=? AND payload_bytes=length(payload)",
            (key, _OBSERVATION_MAX_BYTES),
        ).fetchone()
        return row is not None

    def observation_key_for(self, asset, fingerprints, settings):
        if not self.raw_observations_configured or settings.workflow_version != 3 or asset.pair_conflict:
            return None
        from ..analysis import RAW_EXTENSIONS
        from .observation_cache import observation_key

        decoder = asset.path.suffix.lower()
        signature = {**self._measurement_signature, "settings": {
            **self._measurement_signature["settings"],
            "raw_decoder": decoder if decoder in RAW_EXTENSIONS else None,
            "full_source_histogram": bool(settings.decision_policy),
        }}
        return observation_key(fingerprints, signature, family=(asset.path, *asset.companions))

    def put_observation(self, key, record, *, pinned_keys=(), should_cancel=None):
        """Persist a successful measurement without retaining its decision."""
        from .raw_observation import encode_raw_observation

        if should_cancel and should_cancel():
            return False
        return self._put_observation_payload(key, encode_raw_observation(record), pinned_keys=pinned_keys,
                                             should_cancel=should_cancel)

    def _get_observation_payload(self, key):
        if not isinstance(key, str) or not _OBSERVATION_KEY.fullmatch(key):
            return None
        row = self.connection.execute(
            "SELECT payload,payload_sha256,payload_bytes FROM raw_observations_v1 "
            "WHERE observation_key=? AND payload_bytes<=? AND payload_bytes=length(payload)",
            (key, _OBSERVATION_MAX_BYTES),
        ).fetchone()
        if row is None:
            return None
        payload, digest, size = row
        if (not isinstance(payload, bytes) or size != len(payload) or size > _OBSERVATION_MAX_BYTES
                or sha256(key.encode("ascii") + payload).hexdigest() != digest):
            return None
        try:
            value = json.loads(payload.decode("utf-8"))
            if not isinstance(value, dict) or not value or _json(value).encode("utf-8") != payload:
                return None
        except (ValueError, TypeError, RecursionError, OverflowError):
            return None
        self.connection.execute(
            "UPDATE raw_observations_v1 SET last_access=(SELECT COALESCE(MAX(last_access),0)+1 "
            "FROM raw_observations_v1) WHERE observation_key=? AND payload_sha256=?",
            (key, digest),
        )
        return value

    def _put_observation_payload(self, key, value, *, pinned_keys=(), should_cancel=None):
        if not isinstance(key, str) or not _OBSERVATION_KEY.fullmatch(key) or not isinstance(value, dict) or not value:
            return False
        if should_cancel and should_cancel():
            return False
        try:
            payload = _json(value).encode("utf-8")
        except (ValueError, TypeError, RecursionError, OverflowError):
            return False
        size = len(payload)
        if size > _OBSERVATION_MAX_BYTES or _OBSERVATION_MAX_ROWS < 1:
            return False
        digest = sha256(key.encode("ascii") + payload).hexdigest()
        db = self.connection
        table = self._observation_writer
        # A TEMP-only write must not reserve the main database's writer.
        db.execute("BEGIN" if table == _PENDING_OBSERVATIONS else "BEGIN IMMEDIATE")
        try:
            db.execute(
                f"INSERT OR REPLACE INTO {table} ({_OBSERVATION_COLUMNS}) "
                f"VALUES (?,?,?,?,(SELECT COALESCE(MAX(last_access),0)+1 FROM {table}))",
                (key, payload, digest, size),
            )
            if not self._trim_observations(table, {*pinned_keys, key}) or (should_cancel and should_cancel()):
                db.rollback()
                return False
            db.commit()
            return True
        except BaseException:
            db.rollback()
            raise

    def _trim_observations(self, table, protected):
        db = self.connection
        rows, total = db.execute(
            f"SELECT COUNT(*),COALESCE(SUM(payload_bytes),0) FROM {table}"
        ).fetchone()
        if rows <= _OBSERVATION_MAX_ROWS and total <= _OBSERVATION_MAX_BYTES:
            return True
        victims = []
        for old_key, old_size in db.execute(
            f"SELECT observation_key,payload_bytes FROM {table} ORDER BY last_access,observation_key"
        ):
            if old_key in protected:
                continue
            victims.append((old_key,))
            rows -= 1
            total -= old_size
            if rows <= _OBSERVATION_MAX_ROWS and total <= _OBSERVATION_MAX_BYTES:
                db.executemany(f"DELETE FROM {table} WHERE observation_key=?", victims)
                return True
        return False

    def publish_observations(self, *, should_cancel=None):
        """Publish worker-private rows together after the final model check."""
        if self._observation_writer != _PENDING_OBSERVATIONS:
            return True
        if should_cancel and should_cancel():
            return False
        db = self.connection
        db.execute("BEGIN IMMEDIATE")
        try:
            offset = db.execute(f"SELECT COALESCE(MAX(last_access),0) FROM {_OBSERVATIONS}").fetchone()[0]
            db.execute(
                f"INSERT OR REPLACE INTO {_OBSERVATIONS} ({_OBSERVATION_COLUMNS}) "
                f"SELECT observation_key,payload,payload_sha256,payload_bytes,last_access+? FROM {_PENDING_OBSERVATIONS}",
                (offset,),
            )
            if not self._trim_observations(_OBSERVATIONS, set()):
                db.rollback()
                return False
            db.execute(f"DELETE FROM {_PENDING_OBSERVATIONS}")
            if should_cancel and should_cancel():
                db.rollback()
                return False
            db.commit()
            return True
        except BaseException:
            db.rollback()
            raise

    def get_vector(self, digest, model):
        import numpy as np
        row = self.connection.execute("SELECT vector FROM group_vectors WHERE source_sha=? AND model=?",
                                      (digest, model)).fetchone()
        if row and len(row[0]) in (4*128, 4*512, 4*1536):
            vec = np.frombuffer(row[0], dtype="<f4")
            if np.isfinite(vec).all():
                return vec.tolist()
        return None

    def put_vector(self, digest, model, vector):
        import numpy as np
        data = np.asarray(vector, dtype="<f4").tobytes()
        self.connection.execute("INSERT OR REPLACE INTO group_vectors VALUES (?,?,?)", (digest, model, data))
        # Cap storage without counting the table or sorting every image.
        self.connection.execute("DELETE FROM group_vectors WHERE rowid <= "
                                "(SELECT MAX(rowid)-8192 FROM group_vectors)")

    def clear(self):
        self.connection.execute("DELETE FROM analysis_checkpoints WHERE analysis_key=?", (self.key,))

    def close(self):
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
