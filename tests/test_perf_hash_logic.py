"""PR-03 (8.1): avoid redundant probe hashing without weakening integrity.

Empty observation store => no probe hash at all. Unknown/SQL error =>
old probing path. Executor lives for the run. Probe results are typed
and carry their fingerprints instead of discarding them.
"""
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from otis_culling.diagnostics import timing
from otis_culling.performance.cache_probe import CacheProbe, ProbeResult
from otis_culling.sources.fingerprints import FingerprintCancelled


def _asset(i):
    return SimpleNamespace(asset_id=f"a{i}", path=Path(f"DSC{i:05d}.ARW"),
                           companions=(Path(f"DSC{i:05d}.xmp"),))


class _Store:
    raw_observations_configured = True

    def __init__(self, hits=(), any_observation=True, any_error=False):
        self.hits = set(hits)
        self._any = any_observation
        self._any_error = any_error

    def has_any_observation(self):
        if self._any_error:
            raise sqlite3.Error("boom")
        return self._any

    def observation_key_for(self, asset, fingerprints, settings):
        return f"{asset.asset_id:0>64}"[-64:]

    def has_observation(self, key):
        return key.lstrip("0") in self.hits


def _hash_counter():
    calls = []

    def hash_fn(paths, should_cancel=None):
        calls.append(paths)
        return {str(p): {"sha256": "x"} for p in paths}

    return calls, hash_fn


def test_empty_store_skips_probe_hash_entirely():
    calls, hash_fn = _hash_counter()
    probe = CacheProbe(_Store(any_observation=False), SimpleNamespace(),
                       lambda: False, hash_fn=hash_fn)
    with timing.perf_run() as counters:
        assert probe.misses([_asset(i) for i in range(5)]) == {f"a{i}" for i in range(5)}
    assert calls == [], "empty store must not hash a single family"
    assert counters.snapshot()["avoided_probe"] == 5
    probe.close()


def test_store_error_keeps_old_probing_path():
    calls, hash_fn = _hash_counter()
    probe = CacheProbe(_Store(hits={"a0"}, any_error=True), SimpleNamespace(),
                       lambda: False, hash_fn=hash_fn)
    assert probe.misses([_asset(0), _asset(1)]) == {"a1"}
    assert len(calls) == 2, "unknown store state must not skip probing"
    probe.close()


def test_store_without_any_check_keeps_old_path():
    calls, hash_fn = _hash_counter()
    store = _Store(hits={"a0"})
    store.has_any_observation = None
    probe = CacheProbe(store, SimpleNamespace(), lambda: False, hash_fn=hash_fn)
    assert probe.misses([_asset(0)]) == set()
    assert len(calls) == 1
    probe.close()


def test_probe_result_is_typed_and_keeps_fingerprints():
    calls, hash_fn = _hash_counter()
    probe = CacheProbe(_Store(hits={"a1"}), SimpleNamespace(), lambda: False,
                       hash_fn=hash_fn)
    results = probe.probe([_asset(0), _asset(1)])
    assert all(isinstance(r, ProbeResult) for r in results)
    by_id = {r.asset_id: r for r in results}
    assert by_id["a0"].hit is False and by_id["a1"].hit is True
    assert by_id["a0"].family == (_asset(0).path, *_asset(0).companions)
    assert by_id["a0"].fingerprints[str(_asset(0).path)]["sha256"] == "x"
    assert by_id["a0"].generation == by_id["a1"].generation >= 1
    probe.close()


def test_executor_reused_across_batches_and_closed():
    calls, hash_fn = _hash_counter()
    probe = CacheProbe(_Store(), SimpleNamespace(), lambda: False,
                       workers=2, hash_fn=hash_fn)
    probe.misses([_asset(0)])
    first = probe._executor
    assert first is not None
    probe.misses([_asset(1)])
    assert probe._executor is first, "executor must live for the whole run"
    probe.close()
    assert probe._executor is None
    time.sleep(0.1)
    assert not [t for t in threading.enumerate() if t.name.startswith("otis-cache-probe")]


def test_probe_cancel_still_raises_and_releases():
    flag = threading.Event()

    def hash_fn(paths, should_cancel=None):
        flag.set()
        time.sleep(0.05)
        return {}

    probe = CacheProbe(_Store(), SimpleNamespace(), flag.is_set, workers=2,
                       hash_fn=hash_fn)
    with pytest.raises(FingerprintCancelled):
        probe.misses([_asset(i) for i in range(20)])
    probe.close()
    time.sleep(0.2)
    assert not [t for t in threading.enumerate() if t.name.startswith("otis-cache-probe")]


def test_real_store_has_any_observation(tmp_path):
    from otis_culling.core import CullingSettings
    from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore

    src = tmp_path / "src"
    src.mkdir()
    store = AnalysisCheckpointStore(tmp_path / "analysis.db", src, None,
                                    CullingSettings(), "cpu")
    assert store.has_any_observation() is False
    assert store._put_observation_payload("a" * 64, {"v": 1})
    assert store.has_any_observation() is True
    store.close()
