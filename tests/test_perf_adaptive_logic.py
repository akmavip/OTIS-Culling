"""PR-02: adaptive lane / I/O admission (non-Qt).

Dimension headers are memoized per file identity, the k=2 spike assumption
becomes an enforced full-res decode token gate, lane hash reads share an
I/O budget, and planner limits stay conservative without the gate.
"""
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from otis_culling.performance.perf_planner import GIB, io_workers_for, plan_lanes


def test_io_workers_conservative_matrix():
    assert io_workers_for(None) == 2          # unknown machine: conservative
    assert io_workers_for(2) == 2
    assert io_workers_for(4) == 2
    assert io_workers_for(8) == 4
    assert io_workers_for(64) == 4            # initial cap per run, not per machine


def test_spike_gate_value_matters_to_planner():
    # Without a token gate every lane may spike at once (k = lanes): the
    # planner must admit far fewer lanes than with the enforced k=2 gate.
    gated = plan_lanes(16 * GIB, 9 * GIB, 14, int(0.6 * GIB), int(1.2 * GIB), k=2)
    ungated = plan_lanes(16 * GIB, 9 * GIB, 14, int(0.6 * GIB), int(1.2 * GIB), k=16)
    assert gated.workers > ungated.workers


def test_media_dimensions_memoized_by_file_identity(tmp_path, monkeypatch):
    from otis_culling.media import analysis_frame_v3
    from otis_culling.workflows import adaptive_prefetch

    photo = tmp_path / "a.jpg"
    Image.new("RGB", (120, 90)).save(photo)
    asset = SimpleNamespace(asset_id="a", media_type="JPG", path=photo)
    calls = []
    real = analysis_frame_v3.raster_dimensions

    def counted(path):
        calls.append(path)
        return real(path)

    monkeypatch.setattr(analysis_frame_v3, "raster_dimensions", counted)
    adaptive_prefetch.clear_dimension_memo()
    assert adaptive_prefetch.media_dimensions(asset) == (120, 90)
    assert adaptive_prefetch.media_dimensions(asset) == (120, 90)
    assert len(calls) == 1, "second lookup must not re-read the header"
    Image.new("RGB", (200, 100)).save(photo)   # file identity changes
    assert adaptive_prefetch.media_dimensions(asset) == (200, 100)
    assert len(calls) == 2


def test_full_res_gate_bounds_concurrent_decode(tmp_path):
    from otis_culling.media.analysis_frame_v3 import FrameLease
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    photo = tmp_path / "a.jpg"
    Image.new("RGB", (64, 48)).save(photo)
    fingerprint = capture_source_fingerprints((photo,))[str(photo)]
    gate = threading.Semaphore(2)
    active = {"now": 0, "max": 0}
    lock = threading.Lock()

    def loader(path, max_side=0):
        with lock:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
        time.sleep(0.08)
        with lock:
            active["now"] -= 1
        return np.zeros((48, 64, 3), dtype=np.uint8)

    leases = [FrameLease((photo, fingerprint), None, loader, gate=gate)
              for _ in range(5)]
    threads = [threading.Thread(target=lease.get, args=(photo,)) for lease in leases]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert active["max"] <= 2
    assert all(lease.full is not None for lease in leases)


def test_full_res_gate_cancel_while_waiting(tmp_path):
    from otis_culling.media.analysis_frame_v3 import FrameLease
    from otis_culling.sources.fingerprints import (
        FingerprintCancelled, capture_source_fingerprints)

    photo = tmp_path / "a.jpg"
    Image.new("RGB", (64, 48)).save(photo)
    fingerprint = capture_source_fingerprints((photo,))[str(photo)]
    gate = threading.Semaphore(1)
    gate.acquire()  # token held elsewhere
    lease = FrameLease((photo, fingerprint), None,
                       lambda path, max_side=0: np.zeros((4, 4, 3), dtype=np.uint8),
                       should_cancel=lambda: True, gate=gate)
    with pytest.raises(FingerprintCancelled):
        lease.get(photo)
    gate.release()


def test_hash_reads_use_io_gate(tmp_path):
    from otis_culling.sources import fingerprints

    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"x" * 4096)
    events = []

    class Gate:
        def acquire(self, timeout=None):
            events.append("acquire")
            return True

        def release(self):
            events.append("release")

    fingerprints.set_io_gate(Gate())
    try:
        fingerprints.capture_source_fingerprints((photo,), purpose="pre")
    finally:
        fingerprints.set_io_gate(None)
    assert events == ["acquire", "release"]
