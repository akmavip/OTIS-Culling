"""Raw observation storage is bounded independently of retry/vector data."""
from hashlib import sha256
import sqlite3

import pytest

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.storage import analysis_checkpoints
from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore


def key(name):
    return sha256(name.encode()).hexdigest()


def open_store(tmp_path, *, provider="stub"):
    return AnalysisCheckpointStore(tmp_path / "private" / "checkpoints.db",
                                   tmp_path / "photos", None, CullingSettings(), provider)


def set_limit(monkeypatch, *, rows=2, size=1024):
    monkeypatch.setattr(analysis_checkpoints, "_OBSERVATION_MAX_ROWS", rows)
    monkeypatch.setattr(analysis_checkpoints, "_OBSERVATION_MAX_BYTES", size)


def test_observations_share_database_and_survive_retry_context_changes(tmp_path):
    versioned_key = key("observation")
    asset = PhotoAsset("photo", tmp_path / "photos" / "photo.jpg", tmp_path / "photos", "photo.jpg")
    record = PhotoAnalysis(asset=asset, decision=PhotoDecision(asset_id=asset.asset_id))
    payload = {"measurements": {"source": [1, 2, 3]}}
    vector = [0.25] * 128
    with open_store(tmp_path) as store:
        store.put(record)
        store.put_vector("source", "model", vector)
        assert store.get(record.asset.asset_id) is not None
        assert store._put_observation_payload(versioned_key, payload)
        store.clear()
        assert store.get(record.asset.asset_id) is None
        assert store.get_vector("source", "model") == vector
        assert store._get_observation_payload(versioned_key) == payload
    with open_store(tmp_path, provider="next-stub") as store:
        assert store._get_observation_payload(versioned_key) == payload
        assert store.get_vector("source", "model") == vector
    assert sorted(path.name for path in (tmp_path / "private").iterdir()) == ["checkpoints.db"]


def test_lru_access_survives_reopen_and_discards_oldest_unpinned(tmp_path, monkeypatch):
    set_limit(monkeypatch, rows=3)
    a, b, c, d = [key(name) for name in "abcd"]
    with open_store(tmp_path) as store:
        for k, name in zip((a, b, c), "abc"):
            assert store._put_observation_payload(k, {"sample": name})
        assert store._get_observation_payload(a) == {"sample": "a"}
    with open_store(tmp_path) as store:
        assert store._put_observation_payload(d, {"sample": "d"}, pinned_keys=(b,))
        assert store._get_observation_payload(b) == {"sample": "b"}
        assert store._get_observation_payload(c) is None
        assert store._get_observation_payload(a) == {"sample": "a"}
        assert store._get_observation_payload(d) == {"sample": "d"}


def test_byte_budget_counts_utf8_and_does_not_delete_an_oversized_updates_prior_row(tmp_path, monkeypatch):
    a, b, c = [key(name) for name in "abc"]
    set_limit(monkeypatch, rows=10, size=29)
    with open_store(tmp_path) as store:
        assert store._put_observation_payload(a, {"name": "ààà"})
        assert store._put_observation_payload(b, {"name": "ôôô"})
        assert store._get_observation_payload(a) is None
        assert store._get_observation_payload(b) == {"name": "ôôô"}
        assert not store._put_observation_payload(b, {"name": "é" * 20})
        assert store._get_observation_payload(b) == {"name": "ôôô"}
        assert store._put_observation_payload(c, {"name": "c"})
        assert store._get_observation_payload(b) == {"name": "ôôô"}


def test_all_older_keys_pinned_refuses_publication_without_eviction(tmp_path, monkeypatch):
    set_limit(monkeypatch)
    a, b, c = [key(name) for name in "abc"]
    with open_store(tmp_path) as store:
        for older in (a, b):
            assert store._put_observation_payload(older, {"sample": older})
        assert not store._put_observation_payload(c, {"sample": c}, pinned_keys=(a, b))
        assert store._get_observation_payload(c) is None
        assert store._get_observation_payload(a) == {"sample": a}
        assert store._get_observation_payload(b) == {"sample": b}


def test_checksum_is_bound_to_key_and_has_an_integrity_gate(tmp_path):
    first, second = [key(name) for name in ("first", "second")]
    with open_store(tmp_path) as store:
        assert store._put_observation_payload(first, {"value": 1})
        assert store._put_observation_payload(second, {"value": 2})
        db = store.connection
        payload, digest, size = db.execute(
            "SELECT payload, payload_sha256, payload_bytes FROM raw_observations_v1 WHERE observation_key=?",
            (first,),
        ).fetchone()
        db.execute(
            "UPDATE raw_observations_v1 SET payload=?, payload_sha256=?, payload_bytes=? WHERE observation_key=?",
            (payload, digest, size, second),
        )
        assert store._get_observation_payload(second) is None
        db.execute("UPDATE raw_observations_v1 SET payload_sha256=? WHERE observation_key=?", ("0" * 64, first))
        assert store._get_observation_payload(first) is None
        assert store._put_observation_payload(first, {"value": 3})
        assert store._get_observation_payload(first) == {"value": 3}


@pytest.mark.parametrize("payload", [b"[]", b"{}", b'{"data":NaN}', b'{"a":1,"a":2}', b"\xff"])
def test_invalid_persisted_json_is_a_miss_even_with_a_valid_checksum(tmp_path, payload):
    observation = key("invalid")
    with open_store(tmp_path) as store:
        assert store._put_observation_payload(observation, {"value": 1})
        digest = sha256(observation.encode("ascii") + payload).hexdigest()
        store.connection.execute(
            "UPDATE raw_observations_v1 SET payload=?, payload_sha256=?, payload_bytes=? WHERE observation_key=?",
            (payload, digest, len(payload), observation),
        )
        assert store._get_observation_payload(observation) is None


def test_cancellation_and_failed_sqlite_write_never_partially_publish_or_evict(tmp_path, monkeypatch):
    set_limit(monkeypatch, rows=1)
    a, b = [key(name) for name in "ab"]
    with open_store(tmp_path) as store:
        assert store._put_observation_payload(a, {"sample": "a"})
        checks = iter([False, True])
        assert not store._put_observation_payload(b, {"sample": "b"}, should_cancel=lambda: next(checks))
        assert store._get_observation_payload(b) is None
        assert store._get_observation_payload(a) == {"sample": "a"}

        store.connection.execute("""
            CREATE TEMP TRIGGER reject_observation BEFORE INSERT ON raw_observations_v1
            BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="synthetic failure"):
            store._put_observation_payload(b, {"sample": "b"})
        assert store._get_observation_payload(b) is None
        assert store._get_observation_payload(a) == {"sample": "a"}
