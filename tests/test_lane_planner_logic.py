"""v11.9 lane planner: per-machine lane admission from measured per-asset RSS (non-Qt)."""
from otis_culling.performance.perf_planner import GIB, plan_lanes

TYPICAL = int(0.65 * GIB)
SPIKE = int(1.2 * GIB)


def test_matrix_machines():
    # Test box: 16 GiB / 14 physical cores, 9 GiB free -> RAM bound, not the old 4-6 lanes.
    p = plan_lanes(16 * GIB, 9 * GIB, 14, TYPICAL, SPIKE)
    assert (p.workers, p.limit, p.reason) == (8, "RAM", "ADAPTIVE")
    # Owner box class: 64 GiB / 16 cores -> CPU bound (cores - 2).
    p = plan_lanes(64 * GIB, 50 * GIB, 16, TYPICAL, SPIKE)
    assert (p.workers, p.limit) == (14, "CPU")
    # Many cores: hard cap 16.
    p = plan_lanes(64 * GIB, 50 * GIB, 24, TYPICAL, SPIKE)
    assert (p.workers, p.limit) == (16, "CAP")
    # Small machine with little free RAM: serial, never zero.
    p = plan_lanes(8 * GIB, 3 * GIB, 4, TYPICAL, SPIKE)
    assert (p.workers, p.limit, p.reason) == (1, "RAM", "SERIAL_MEMORY")


def test_spikes_bounded_by_k():
    total, cores, t, s = 64 * GIB, 64, 1 * GIB, 3 * GIB
    reserve = plan_lanes(total, total, cores, t, s).reserve_bytes
    # cost(n) = n*t + min(n, 2)*(s - t): 3, 6, 7, 8 GiB
    assert plan_lanes(total, reserve + 6 * GIB, cores, t, s).workers == 2
    assert plan_lanes(total, reserve + 7 * GIB, cores, t, s).workers == 3
    assert plan_lanes(total, reserve + 8 * GIB, cores, t, s).workers == 4
    assert plan_lanes(total, reserve + 8 * GIB, cores, t, s, k=4).workers == 2


def test_invalid_inputs_return_one():
    for args in ((0, GIB, 4, TYPICAL, SPIKE), (8 * GIB, 9 * GIB, 4, TYPICAL, SPIKE),
                 (8 * GIB, GIB, 0, TYPICAL, SPIKE), (8 * GIB, GIB, 4, 0, SPIKE),
                 (8 * GIB, GIB, 4, TYPICAL, -1)):
        p = plan_lanes(*args)
        assert (p.workers, p.reason) == (1, "UNKNOWN_RESOURCES")


# ---- Task 2: pool admission uses per-asset statistics ----------------------
from collections import deque
from types import SimpleNamespace

import psutil
import pytest

from otis_culling.diagnostics import timing
from otis_culling.performance import analysis_pool as ap
from otis_culling.workflows import adaptive_prefetch

MP36 = (7168, 5120)
MP24 = (6000, 4000)


def _s(peak_gib, mean_gib, dims):
    """One per-asset sample: (peak_bytes, mean_bytes, pixels)."""
    return (int(peak_gib * GIB), int(mean_gib * GIB), dims[0] * dims[1])


def _pool(tmp_path=None):
    face = SimpleNamespace(landmarker_path="face.task", blinkcnn_path=None)
    kw = {} if tmp_path is None else {"profile_path": tmp_path / "lane-profile.json"}
    return ap.OrderedAnalysisPool(face, SimpleNamespace(), SimpleNamespace(), lambda: False, **kw)


def _raw(i):
    return SimpleNamespace(asset_id=f"a{i}", media_type="RAW", path=f"DSC{i:05d}.ARW")


@pytest.fixture
def machine(monkeypatch):
    marks = []
    state = {"total": 16 * GIB, "available": 9 * GIB, "cores": 14, "dims": MP36}
    monkeypatch.setattr(psutil, "virtual_memory",
                        lambda: SimpleNamespace(total=state["total"], available=state["available"]))
    monkeypatch.setattr(psutil, "cpu_count", lambda logical=True: state["cores"] * (2 if logical else 1))
    monkeypatch.setattr(adaptive_prefetch, "media_dimensions", lambda asset: state["dims"])
    monkeypatch.setattr(timing, "mark", lambda event, **kw: marks.append((event, kw)))
    state["marks"] = marks
    return state


def _plan_marks(state):
    return [kw for event, kw in state["marks"] if event == "V11_ANALYSIS_PLAN"]


def test_target_uses_typical_not_peak(machine):
    pool = _pool()
    pool.samples = deque([_s(0.6, 0.6, MP36)] * 10 + [_s(1.2, 1.2, MP36)], maxlen=128)
    pool.peak = int(1.2 * GIB)
    workers, reason = pool._target([_raw(1)])
    assert (workers, reason) == (8, "ADAPTIVE")   # old cost max(1.25*peak, peak+12*px) admitted 4
    mark = _plan_marks(machine)[-1]
    assert mark["limit"] == "RAM" and mark["samples"] == 11 and mark["seeded"] is False
    assert mark["typical_bytes"] == int(0.6 * GIB)


def test_typical_is_time_average_not_asset_peak(machine):
    # Probe B1 (v11.9 attempt 1): every 36 MP RAW peaks ~1 GiB briefly while decoding, but
    # a lane averages ~0.6 GiB over an asset. Admission must use the average, spike as margin.
    pool = _pool()
    pool.samples = deque([_s(1.0, 0.6, MP36)] * 20, maxlen=128)
    pool.peak = int(1.0 * GIB)
    workers, _ = pool._target([_raw(1)])
    assert workers == 9                            # 9*0.6 + 2*0.4 <= 9 - 2.5 GiB
    mark = _plan_marks(machine)[-1]
    assert (mark["typical_bytes"], mark["spike_bytes"]) == (int(0.6 * GIB), int(1.0 * GIB))


def test_profile_tolerates_utf8_bom(tmp_path):
    path = tmp_path / "lane-profile.json"
    lp.write_lane_profile(path, "m1", "RAW-36", typical=600, spike=1200, samples=20, max_pixels=99)
    path.write_bytes(bytes([0xEF, 0xBB, 0xBF]) + path.read_bytes())
    assert lp.read_lane_profile(path, "m1", "RAW-36")["typical"] == 600


def test_unseen_larger_media_raises_spike(machine):
    pool = _pool()
    px24 = MP24[0] * MP24[1]
    pool.samples = deque([_s(0.6, 0.6, MP24)] * 10, maxlen=128)
    pool.peak = int(0.6 * GIB)
    pool._target([_raw(1)])                        # pending photo is 36.7 MP, never measured
    mark = _plan_marks(machine)[-1]
    assert mark["spike_bytes"] == int(0.6 * GIB) + 12 * (MP36[0] * MP36[1] - px24)


def test_memory_pressure_pops_idle_now(machine, monkeypatch):
    pool = _pool()
    pool.samples = deque([_s(0.6, 0.6, MP36)] * 10, maxlen=128)
    pool.peak = int(0.6 * GIB)
    monkeypatch.setattr(ap.OrderedAnalysisPool, "_start", lambda self: self.lanes.append(
        SimpleNamespace(pending=None, peak=0, rss_now=0, close=lambda: None)))
    pool._update_lanes(4, "ADAPTIVE")
    machine["available"] = GIB // 2
    workers, reason = pool._target([_raw(1)])
    assert (workers, reason) == (3, "MEMORY_PRESSURE")
    pool._update_lanes(workers, reason)
    assert len(pool.lanes) == 3, "memory pressure pops an idle lane at once"
    pool.close()


# ---- Task 3: lane profile seed / write --------------------------------------
from otis_culling.performance import lane_profile as lp


def test_profile_roundtrip_and_key_mismatch(tmp_path):
    path = tmp_path / "lane-profile.json"
    lp.write_lane_profile(path, "m1", "RAW-36", typical=600, spike=1200, samples=20, max_pixels=99)
    got = lp.read_lane_profile(path, "m1", "RAW-36")
    assert (got["typical"], got["spike"], got["max_pixels"]) == (600, 1200, 99)
    assert lp.read_lane_profile(path, "m1", "RAW-24") is None
    assert lp.read_lane_profile(path, "m2", "RAW-36") is None
    path.write_text("{broken", encoding="utf-8")
    assert lp.read_lane_profile(path, "m1", "RAW-36") is None


def test_seed_skips_witness(tmp_path, machine, monkeypatch):
    from test_analysis_pool_logic import _FakeLane
    events, spawned = [], []
    monkeypatch.setattr(ap.OrderedAnalysisPool, "_start", lambda self: (
        spawned.append(len(events)), self.lanes.append(_FakeLane(events, {}))))
    assets = [_raw(i) for i in range(6)]
    lp.write_lane_profile(tmp_path / "lane-profile.json", lp.machine_key(), lp.media_class(assets),
                          typical=int(0.6 * GIB), spike=int(1.2 * GIB), samples=40,
                          max_pixels=MP36[0] * MP36[1])
    pool = _pool(tmp_path)
    try:
        got = list(pool.score_batch(assets))
    finally:
        pool.close()
    assert [a.asset_id for a, _ in got] == [a.asset_id for a in assets]
    first_ready = next(i for i, e in enumerate(events) if e[0] == "result-ready")
    assert sum(1 for s in spawned if s <= first_ready) >= 2, "seeded pool opens several lanes before any result"
    assert any(e == "V11_LANE_PROFILE" and kw["action"] == "seed_hit" for e, kw in machine["marks"])


def test_close_writes_only_with_enough_samples(tmp_path, machine):
    assets = [_raw(1)]
    pool = _pool(tmp_path)
    pool._media = lp.media_class(assets)
    pool.samples = deque([_s(0.6, 0.6, MP36)] * 7, maxlen=128)
    pool.close()
    assert not (tmp_path / "lane-profile.json").exists()
    pool = _pool(tmp_path)
    pool._media = lp.media_class(assets)
    pool.samples = deque([_s(0.6, 0.6, MP36)] * 8, maxlen=128)
    pool.close()
    got = lp.read_lane_profile(tmp_path / "lane-profile.json", lp.machine_key(), lp.media_class(assets))
    assert got["samples"] == 8 and got["typical"] == int(0.6 * GIB)
