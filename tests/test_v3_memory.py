import multiprocessing as mp

import pytest
from PIL import Image
import numpy as np

from otis_culling.media.analysis_frame_v3 import FrameLease, FrameBudget
from otis_culling.sources.fingerprints import capture_source_fingerprints, FingerprintCancelled


def test_budget_lives_until_lease_close(tmp_path):
    path = tmp_path / "a.jpg"
    Image.new("RGB", (32, 32)).save(path)
    key = path, capture_source_fingerprints([path])[str(path)]
    ctx = mp.get_context("spawn")
    budget = FrameBudget(ctx, 5 * 3072)
    gate = ctx.Semaphore(2)

    def lease(loader):
        return FrameLease(key, None, loader, gate=gate, budget=budget)

    frames = [lease(lambda *a, **kw: np.zeros((32, 32, 3), dtype=np.uint8)) for _ in range(5)]
    for frame in frames:
        assert frame.get(path) is not None
    assert budget.used.value == 5 * 3072
    with pytest.raises(FingerprintCancelled):
        budget.reserve(1, lambda: True)
    for frame in frames:
        frame.close()
        frame.close()
    assert budget.used.value == 0
    assert lease(lambda *a, **kw: None).get(path) is None
    assert budget.used.value == 0


def _hold_frame(budget):
    budget.reserve(128, None)


def test_spawned_worker_budget_is_shared():
    ctx = mp.get_context("spawn")
    budget = FrameBudget(ctx, 512)
    worker = ctx.Process(target=_hold_frame, args=(budget,))
    worker.start()
    worker.join(15)
    assert worker.exitcode == 0
    worker.close()
    assert budget.used.value == 128
    budget.release(128)


def test_lane_limit_requires_sustained_comparable_windows():
    from otis_culling.performance.perf_planner import ThroughputWindows
    window = ThroughputWindows()
    now, done = 0., 0
    for lanes, seconds in ((4, 10.), (6, 9.6)):
        window.observe(lanes, done, now, busy=True)
        for _ in range(3):
            now += seconds
            done += 24
            window.observe(lanes, done, now, busy=True)
    assert window.limit(6) == 4
    assert window.limit(8) == 8  # an unmeasured safe target is not suppressed
    assert window.limit(2) == 2  # never exceed the planner
    for _ in range(4):
        now += 20
        done += 24
        window.observe(4, done, now, busy=False)
    assert window.limit(6) == 4
