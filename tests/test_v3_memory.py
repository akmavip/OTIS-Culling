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
