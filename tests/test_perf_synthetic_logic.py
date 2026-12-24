"""Synthetic performance contracts (TDD style, not an album benchmark).

1. Serial reference vs continuous pool over the same immutable source
   must produce identical business state per asset (plan invariant 3).
2. Lane mechanics: with fixed fake delays, continuous dispatch finishes
   far sooner than serial execution of the same work.
3. Counter witness: a pool run reports submitted/committed and hash
   purposes, so wasted work is visible instead of guessed.
"""
import time
from types import SimpleNamespace

from PIL import Image

from otis_culling.diagnostics import timing
from otis_culling.diagnostics.parity import business_snapshot, diff_snapshots
from otis_culling.performance.analysis_pool import OrderedAnalysisPool
from otis_culling.workflows.stream_analysis import analyze_stream, source_roots
from test_analysis_pool_logic import _FakeLane, _assets
from test_perf_continuous_logic import _run_stream, _settings


def test_serial_vs_continuous_business_parity(tmp_path, monkeypatch):
    for i in range(17):
        Image.new("RGB", (96, 72), (40 + i * 7 % 180, 90, 110)).save(
            tmp_path / f"{i:02d}.jpg")
    roots = source_roots(tmp_path, None, "JPG_PLUS_RAW")
    serial = analyze_stream(roots, _settings())
    continuous, pool, published, report = _run_stream(tmp_path, monkeypatch, [1, 8, 8])
    assert len(serial) == len(continuous) == 17
    diffs = diff_snapshots(business_snapshot(serial),
                           business_snapshot(continuous))
    assert diffs == [], f"business parity broken: {diffs[:5]}"


def test_continuous_dispatch_beats_serial_mechanics(monkeypatch):
    delays = {f"a{i}": 0.05 for i in range(24)}
    face = SimpleNamespace(landmarker_path="face.task", blinkcnn_path=None)
    pool = OrderedAnalysisPool(face, SimpleNamespace(), SimpleNamespace(),
                               lambda: False)
    events = []

    def fake_start(self):
        lane = _FakeLane(events, delays)
        with pool._lanes_lock:
            self.lanes.append(lane)
        return lane

    monkeypatch.setattr(OrderedAnalysisPool, "_start", fake_start)
    monkeypatch.setattr(pool, "_target", lambda assets: (3, "ADAPTIVE"))
    started = time.monotonic()
    try:
        seqs = [pool.submit(asset) for asset in _assets(*delays)]
        got = 0
        deadline = started + 10
        pending = list(seqs)
        while pending and time.monotonic() < deadline:
            for seq in list(pending):
                ready, result = pool.poll(seq, timeout=0.01)
                if ready:
                    assert result is not None
                    pending.remove(seq)
                    got += 1
    finally:
        pool.close()
    elapsed = time.monotonic() - started
    serial_floor = sum(delays.values())          # 1.20s of fake work
    assert got == 24
    assert elapsed < serial_floor * 0.6, \
        f"continuous {elapsed:.2f}s vs serial floor {serial_floor:.2f}s"


def test_pool_run_counter_witness(tmp_path, monkeypatch):
    for i in range(9):
        Image.new("RGB", (80, 64), (70 + i, 90, 110)).save(tmp_path / f"{i}.jpg")
    with timing.perf_run() as counters:
        rows, pool, published, report = _run_stream(tmp_path, monkeypatch, [1, 8])
    snap = counters.snapshot()
    assert len(rows) == 9
    assert snap["admitted"] == 9
    assert snap["committed"] == 9
    # Every asset is hash-verified at its boundaries; purposes are visible.
    assert snap["hash_calls|purpose=pre"] >= 9
    assert snap["hash_calls|purpose=post"] >= 9
    assert snap["decode_calls|frame=preview,kind=raster"] >= 9
