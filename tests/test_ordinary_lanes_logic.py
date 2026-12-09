"""v11.10: lanes for the ordinary "Phân tích" path, cache first (non-Qt)."""
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from otis_culling.sources.fingerprints import FingerprintCancelled


# ---- Task 1: gate + read-only cache lookup ----------------------------------
def test_pool_mode_gate():
    from otis_culling.workflows.stream_analysis import pool_mode

    # Fresh ("Phân tích mới") keeps the pre-v11.10 gate.
    assert pool_mode(True, True, False, True, 4, True) == "FRESH"
    # Ordinary "Phân tích": cold prep, not forced, not resuming.
    assert pool_mode(True, False, False, True, 4, True) == "ORDINARY"
    # Everything else stays serial.
    assert pool_mode(True, False, True, True, 4, True) is None     # resume / CPU fallback
    assert pool_mode(True, True, False, False, 4, True) is None    # parallel disabled
    assert pool_mode(True, False, False, True, 3, True) is None    # selector 3
    assert pool_mode(True, False, False, True, 4, False) is None   # isolated analyzer missing
    assert pool_mode(False, False, False, True, 4, True) is None   # no cold prep (Auto off)
    assert pool_mode(False, True, False, True, 4, True) is None


def _store(tmp_path):
    from otis_culling.core import CullingSettings
    from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore

    src = tmp_path / "src"
    src.mkdir()
    return AnalysisCheckpointStore(tmp_path / "analysis.db", src, None, CullingSettings(), "cpu")


def test_has_observation_read_only(tmp_path):
    store = _store(tmp_path)
    key = "a" * 64
    assert store._put_observation_payload(key, {"v": 1})
    before = store.connection.execute(
        "SELECT last_access FROM raw_observations_v1 WHERE observation_key=?", (key,)).fetchone()
    assert store.has_observation(key) is True
    assert store.has_observation("b" * 64) is False
    assert store.has_observation("not-a-key") is False
    assert store.has_observation(None) is False
    after = store.connection.execute(
        "SELECT last_access FROM raw_observations_v1 WHERE observation_key=?", (key,)).fetchone()
    assert before == after
    store.close()


# ---- Task 2: cache probe + eager feed ---------------------------------------
class _ProbeStore:
    raw_observations_configured = True

    def __init__(self, hits):
        self.hits = set(hits)
        self.threads = set()

    def observation_key_for(self, asset, fingerprints, settings):
        self.threads.add(threading.get_ident())
        return f"{asset.asset_id:0>64}"[-64:]

    def has_observation(self, key):
        self.threads.add(threading.get_ident())
        return key.lstrip("0") in self.hits


def _asset(i):
    return SimpleNamespace(asset_id=f"a{i}", path=Path(f"DSC{i:05d}.ARW"), companions=())


def test_cache_probe_splits_hits():
    from otis_culling.performance.cache_probe import CacheProbe

    store = _ProbeStore({"a1", "a3"})
    probe = CacheProbe(store, SimpleNamespace(), lambda: False, workers=2,
                       hash_fn=lambda paths, should_cancel=None: {str(paths[0]): {"sha256": "x"}})
    assets = [_asset(i) for i in range(5)]
    assert probe.misses(assets) == {"a0", "a2", "a4"}
    assert store.threads == {threading.get_ident()}
    assert probe.misses([]) == set()


def test_cache_probe_hash_error_is_miss():
    from otis_culling.performance.cache_probe import CacheProbe

    def hash_fn(paths, should_cancel=None):
        if "00001" in str(paths[0]):
            raise OSError("locked")
        return {str(paths[0]): {}}

    probe = CacheProbe(_ProbeStore({"a0", "a1"}), SimpleNamespace(), lambda: False, hash_fn=hash_fn)
    assert probe.misses([_asset(0), _asset(1)]) == {"a1"}


def test_cache_probe_cancel():
    from otis_culling.performance.cache_probe import CacheProbe

    flag = threading.Event()

    def hash_fn(paths, should_cancel=None):
        flag.set()
        time.sleep(0.05)
        return {}

    probe = CacheProbe(_ProbeStore(()), SimpleNamespace(), flag.is_set, workers=2, hash_fn=hash_fn)
    with pytest.raises(FingerprintCancelled):
        probe.misses([_asset(i) for i in range(20)])
    time.sleep(0.3)
    assert not [t for t in threading.enumerate() if t.name.startswith("otis-cache-probe")]


def test_score_batch_feeds_before_iteration(monkeypatch):
    from otis_culling.performance import analysis_pool as ap

    face = SimpleNamespace(landmarker_path="face.task", blinkcnn_path=None)
    pool = ap.OrderedAnalysisPool(face, SimpleNamespace(), SimpleNamespace(), lambda: False)
    monkeypatch.setattr(pool, "_ensure_dispatcher", lambda: None)
    it = pool.score_batch([_asset(0), _asset(1)])
    assert pool._feed.qsize() == 2
    it.close()


# ---- Task 3: routing inside the pool batch loop -----------------------------
def test_ordinary_batch_routes_hits_serially():
    from otis_culling.workflows.stream_analysis import pool_candidates, route_scored

    items = [_asset(i) for i in range(4)]
    for a in items:
        a.pair_conflict = False
    items[3].pair_conflict = True
    records = {}
    misses = {"a1", "a2", "a3"}
    sent = pool_candidates(items, records, misses)
    assert [a.asset_id for a in sent] == ["a1", "a2"]      # hit a0 and conflicted a3 stay serial
    got = list(route_scored(items, records, misses, iter([(a, "R" + a.asset_id) for a in sent])))
    assert [(a.asset_id, s) for a, s in got] == [("a0", None), ("a1", "Ra1"), ("a2", "Ra2"), ("a3", None)]
    # FRESH mode (misses=None) keeps the old behaviour: every eligible asset goes to the pool.
    assert [a.asset_id for a in pool_candidates(items, records, None)] == ["a0", "a1", "a2"]
    with pytest.raises(RuntimeError, match="ANALYSIS_ORDER_MISMATCH"):
        list(route_scored(items, records, misses, iter([(items[2], "x"), (items[1], "y")])))
