"""PR-01: continuous scheduler across scanner batches (non-Qt, fake lanes).

The coordinator must feed later batches to the pool before a slow head of
an earlier batch completes, commit strictly in discovery order, bound
in-flight work, and never measure a RAW-first provisional that a later JPG
would replace.
"""
import threading
import time
from contextvars import copy_context
from types import SimpleNamespace

import pytest
from PIL import Image

from otis_culling.core import CullingSettings
from otis_culling.performance.analysis_pool import OrderedAnalysisPool, Result
from otis_culling.sources import scanner as scanner_mod
from otis_culling.workflows.stream_analysis import analyze_stream, source_roots
from test_analysis_pool_logic import _FakeLane, _assets


def _make_pool(monkeypatch, delays, target=3):
    face = SimpleNamespace(landmarker_path="face.task", blinkcnn_path=None)
    pool = OrderedAnalysisPool(face, SimpleNamespace(), SimpleNamespace(), lambda: False)
    events = []

    def fake_start(self):
        lane = _FakeLane(events, delays)
        with pool._lanes_lock:
            self.lanes.append(lane)
        return lane

    monkeypatch.setattr(OrderedAnalysisPool, "_start", fake_start)
    monkeypatch.setattr(pool, "_target", lambda assets: (target, "ADAPTIVE"))
    return pool, events


def test_pool_submit_poll_out_of_order(monkeypatch):
    delays = {"a0": 0.40, "a1": 0.01, "a2": 0.01}
    pool, _ = _make_pool(monkeypatch, delays)
    try:
        seqs = [pool.submit(asset) for asset in _assets("a0", "a1", "a2")]
        assert seqs == sorted(seqs) and len(set(seqs)) == 3
        ready, _ = pool.poll(seqs[0], timeout=0.05)
        assert ready is False, "slow head must not block polling later seqs"
        deadline = time.monotonic() + 5
        got = {}
        while len(got) < 3 and time.monotonic() < deadline:
            for seq in seqs:
                if seq not in got:
                    ready, result = pool.poll(seq, timeout=0.05)
                    if ready:
                        got[seq] = result
        assert set(got) == set(seqs)
        assert all(result is not None for result in got.values())
    finally:
        pool.close()


def test_pool_submit_after_disable_falls_back(monkeypatch):
    pool, _ = _make_pool(monkeypatch, {})
    pool.disabled = True
    seq = pool.submit(_assets("a0")[0])
    ready, result = pool.poll(seq, timeout=0.1)
    assert ready is True and result is None  # serial reference path scores it
    pool.close()


# ---- analyze_stream integration with a fake pool ---------------------------

class _FakePool:
    """Lane stand-in: scores via the real engine in threads, with delays."""

    instances = []

    def __init__(self, face_analyzer, settings, strategy, cancel, profile_path=None):
        from otis_culling import engine

        self.settings = settings
        self.engine = engine
        self.disabled = False
        self.lanes = []
        self.submitted = []          # (asset_id, monotonic)
        self.ready_at = {}
        self._results = {}
        self._lock = threading.Lock()
        self._seq = 0
        self.closed = False
        self.delays = {}
        _FakePool.instances.append(self)

    def submit(self, asset):
        with self._lock:
            seq = self._seq
            self._seq += 1
            self.submitted.append((asset.asset_id, time.monotonic()))
        delay = self.delays.get(asset.asset_id, 0.01)

        def work():
            time.sleep(delay)
            row = self.engine.analyze_asset(asset, self.settings, force_cold=True,
                                            publish_raw=False)
            with self._lock:
                self._results[seq] = Result(row, [], delay, 4242)
                self.ready_at[asset.asset_id] = time.monotonic()

        threading.Thread(target=copy_context().run, args=(work,), daemon=True).start()
        return seq

    def poll(self, seq, timeout=0.0):
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                if seq in self._results:
                    return True, self._results.pop(seq)
            if time.monotonic() >= deadline:
                return False, None
            time.sleep(0.005)

    def abandon(self, seq):
        with self._lock:
            self._results.pop(seq, None)

    def close(self):
        self.closed = True


def _settings():
    import sqlite3

    from otis_culling.otis_profiles import FACTORY, ProfileStore

    store = ProfileStore(sqlite3.connect(":memory:"), CullingSettings(),
                         enable_shoot_v4=True)
    policy = store.snapshot(FACTORY, "less_review", selector_version=4)
    return CullingSettings(workflow_version=3, source_mode="JPG_PLUS_RAW",
                           duplicate_sensitivity=0, decision_policy=policy)


def _run_stream(tmp_path, monkeypatch, batch_sizes, delays_by_index=None,
                should_cancel=lambda: False, on_photo_extra=None):
    from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
    from otis_culling.performance import analysis_pool as ap
    from otis_culling.workflows.adaptive_prefetch import RunStrategy

    roots = source_roots(tmp_path, None, "JPG_PLUS_RAW")
    physical = []
    report = scanner_mod.SourceScanner().scan(
        roots, scanner_mod.ScanOptions(exact_case_ids=True),
        on_batch=lambda batch: physical.extend(batch))
    batches, cursor = [], 0
    for size in batch_sizes:
        batches.append(tuple(physical[cursor:cursor + size]))
        cursor += size
    if cursor < len(physical):
        batches.append(tuple(physical[cursor:]))

    class Replay:
        def scan(self, roots_, options, token, *, on_batch):
            for batch in batches:
                on_batch(batch)
            return report

    _FakePool.instances.clear()
    monkeypatch.setattr(ap, "OrderedAnalysisPool", _FakePool)
    face = object.__new__(IsolatedFaceAnalyzer)
    face.available = True
    face.landmarker_path = "face.task"
    face.blinkcnn_path = None
    published = []
    rows = analyze_stream(
        roots, _settings(), face_analyzer=face, scanner=Replay(),
        strategy=RunStrategy(auto=True, parallel_analysis=True),
        should_cancel=should_cancel,
        on_photo=lambda row, *_: (published.append((row.asset.asset_id, time.monotonic())),
                                          on_photo_extra and on_photo_extra(row)))
    pool = _FakePool.instances[-1]
    return rows, pool, published, report


def _jpeg(path, intensity=90):
    Image.new("RGB", (80, 64), (intensity, 90, 110)).save(path)


def test_dispatch_crosses_batch_boundary_before_slow_head(tmp_path, monkeypatch):
    for i in range(17):
        _jpeg(tmp_path / f"{i:02d}.jpg", 60 + i)
    # Slow head is whichever asset the scanner discovers first; delay it via
    # a pool subclass hook: delay the first submitted asset.
    orig_submit = _FakePool.submit

    def submit(self, asset):
        if not self.submitted:
            self.delays[asset.asset_id] = 0.80
        return orig_submit(self, asset)

    monkeypatch.setattr(_FakePool, "submit", submit)
    rows, pool, published, report = _run_stream(tmp_path, monkeypatch, [1, 8, 8])
    assert len(rows) == 17
    assert [r.asset.asset_id for r in rows] == [a.asset_id for a in report.assets]
    first_id, first_submit = pool.submitted[0]
    later = [t for _, t in pool.submitted[9:]]
    assert later and max(later) < pool.ready_at[first_id], \
        "batch 3 must be dispatched before the slow batch-1 head completes"
    assert published[0][0] == first_id  # commit order is discovery order


def test_raw_first_is_not_measured_when_jpg_arrives(tmp_path, monkeypatch):
    _jpeg(tmp_path / "frame.jpg")
    (tmp_path / "frame.CR3").write_bytes(b"synthetic raw")
    _jpeg(tmp_path / "other.jpg")
    rows, pool, published, report = _run_stream(tmp_path, monkeypatch, [1, 1, 1])
    submitted_ids = [aid for aid, _ in pool.submitted]
    raw_ids = [a.asset_id for a in report.assets if a.media_type == "RAW"]
    assert not raw_ids  # canonical primary is the JPG
    jpg_row = next(r for r in rows if r.asset.path.name == "frame.jpg")
    assert any(p.name == "frame.CR3" for p in jpg_row.asset.companions)
    # The RAW physical asset was never submitted as a provisional primary.
    physical_raw = [aid for aid in submitted_ids
                    if aid not in {r.asset.asset_id for r in rows}]
    assert physical_raw == []


def test_raw_only_asset_is_scored_after_manifest(tmp_path, monkeypatch):
    (tmp_path / "only.CR3").write_bytes(b"synthetic raw")
    _jpeg(tmp_path / "a.jpg")
    rows, pool, published, report = _run_stream(tmp_path, monkeypatch, [1, 1])
    assert len(rows) == 2
    assert {r.asset.path.name for r in rows} == {"only.CR3", "a.jpg"}


def test_admission_is_bounded(tmp_path, monkeypatch):
    for i in range(40):
        _jpeg(tmp_path / f"{i:02d}.jpg", 50 + i)
    orig_submit = _FakePool.submit
    outstanding = {"max": 0, "published": 0}

    def submit(self, asset):
        if not self.submitted:
            self.delays[asset.asset_id] = 0.60
        seq = orig_submit(self, asset)
        outstanding["max"] = max(outstanding["max"],
                                 len(self.submitted) - outstanding["published"])
        return seq

    monkeypatch.setattr(_FakePool, "submit", submit)
    rows, pool, published, report = _run_stream(
        tmp_path, monkeypatch, [8] * 5,
        on_photo_extra=lambda row: outstanding.__setitem__("published", outstanding["published"] + 1))
    assert len(rows) == 40
    assert outstanding["max"] <= 24, "submitted-not-committed must stay bounded"


def test_cancel_returns_empty_and_closes_pool(tmp_path, monkeypatch):
    for i in range(10):
        _jpeg(tmp_path / f"{i:02d}.jpg", 70 + i)
    stop = threading.Event()
    orig_submit = _FakePool.submit

    def submit(self, asset):
        seq = orig_submit(self, asset)
        if len(self.submitted) >= 3:
            stop.set()
        return seq

    monkeypatch.setattr(_FakePool, "submit", submit)
    rows, pool, published, report = _run_stream(
        tmp_path, monkeypatch, [5, 5], should_cancel=stop.is_set)
    assert rows == []
    assert pool.closed
