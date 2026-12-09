"""Non-Qt logic tests for the v11.7 async OrderedAnalysisPool (PD-01..PD-04, PD-09).

Fake lanes stand in for worker processes: each fake lane "scores" an asset
after a configured delay, so completion order can be forced out of order.
No model, no Qt, no real process is started.
"""
import queue
import threading
import time
from types import SimpleNamespace

import pytest

from otis_culling.performance.analysis_pool import OrderedAnalysisPool


class _FakeConn:
    def __init__(self, lane):
        self.lane = lane

    def send(self, request):
        seq, asset = request
        self.lane.events.append(("send", seq, asset.asset_id, time.monotonic()))
        delay = self.lane.delays.get(asset.asset_id, 0.01)

        def work():
            time.sleep(delay)
            # Record the event BEFORE handing the result over: the dispatcher
            # can only observe the result after this append, so timestamps
            # comparing sends/spawns against result-ready stay ordered.
            self.lane.events.append(("result-ready", seq, time.monotonic()))
            if asset.asset_id in self.lane.fail_ids:
                self.lane.results.put(("failed", "FAKE_LANE_ERROR"))
            else:
                row = SimpleNamespace(status="OK", diagnostics=[],
                                      asset=SimpleNamespace(asset_id=asset.asset_id))
                self.lane.results.put(("ok", seq, row, [], delay))

        threading.Thread(target=work, daemon=True).start()

    def poll(self, timeout=0):
        return not self.results_empty()

    def results_empty(self):
        return self.lane.results.empty()

    def recv(self):
        return self.lane.results.get_nowait()


class _FakeLane:
    def __init__(self, events, delays, fail_ids=()):
        self.events = events
        self.delays = delays
        self.fail_ids = set(fail_ids)
        self.results = queue.Queue()
        self.conn = _FakeConn(self)
        self.pending = None
        self.deadline = None
        self.peak = 1024
        self.process = SimpleNamespace(pid=4242, is_alive=lambda: True)
        self.closed = False

    def sample(self):
        pass

    def close(self):
        self.closed = True


def _assets(*ids):
    return [SimpleNamespace(asset_id=aid) for aid in ids]


def _make_pool(monkeypatch, delays, fail_ids=(), target=3):
    face = SimpleNamespace(landmarker_path="face.task", blinkcnn_path=None)
    pool = OrderedAnalysisPool(face, SimpleNamespace(), SimpleNamespace(), lambda: False)
    events = []
    spawned = []

    def fake_start(self):
        lane = _FakeLane(events, delays, fail_ids)
        with pool._lanes_lock:
            self.lanes.append(lane)
        spawned.append(time.monotonic())
        return lane

    monkeypatch.setattr(OrderedAnalysisPool, "_start", fake_start)
    monkeypatch.setattr(pool, "_target", lambda assets: (target, "ADAPTIVE"))
    return pool, events, spawned


def _run(pool, assets):
    return list(pool.score_batch(assets))


def test_in_order_yield_when_lanes_finish_out_of_order(monkeypatch):
    delays = {"a0": 0.01, "a1": 0.30, "a2": 0.01, "a3": 0.01, "a4": 0.01, "a5": 0.01}
    pool, events, _ = _make_pool(monkeypatch, delays)
    try:
        got = _run(pool, _assets("a0", "a1", "a2", "a3", "a4", "a5"))
    finally:
        pool.close()
    assert [a.asset_id for a, _ in got] == ["a0", "a1", "a2", "a3", "a4", "a5"]
    assert all(result is not None for _, result in got)
    # a2 finished long before a1, yet it was held in the reorder buffer.
    ready = {e[1]: e[-1] for e in events if e[0] == "result-ready"}
    assert ready[2] < ready[1]


def test_no_wave_barrier_idle_lane_pulls_next_immediately(monkeypatch):
    delays = {"a0": 0.01, "a1": 0.60, "a2": 0.02, "a3": 0.02, "a4": 0.02, "a5": 0.02}
    pool, events, _ = _make_pool(monkeypatch, delays)
    try:
        got = _run(pool, _assets("a0", "a1", "a2", "a3", "a4", "a5"))
    finally:
        pool.close()
    assert [a.asset_id for a, _ in got] == ["a0", "a1", "a2", "a3", "a4", "a5"]
    sends = {e[1]: e[-1] for e in events if e[0] == "send"}
    ready = {e[1]: e[-1] for e in events if e[0] == "result-ready"}
    # Lanes that finished a2/a3 pulled a4/a5 while a1 was still running:
    # no wave barrier waits for the slowest lane.
    assert sends[4] < ready[1]
    assert sends[5] < ready[1]


def test_hysteresis_keeps_lane_on_single_dip(monkeypatch):
    pool, _, _ = _make_pool(monkeypatch, {})
    try:
        pool._update_lanes(3, "ADAPTIVE")
        assert len(pool.lanes) == 3
        pool._update_lanes(2, "ADAPTIVE")
        assert len(pool.lanes) == 3, "one dip must not pop a lane"
        pool._update_lanes(2, "ADAPTIVE")
        assert len(pool.lanes) == 3, "two dips must not pop a lane"
        pool._update_lanes(2, "ADAPTIVE")
        assert len(pool.lanes) == 2, "third consecutive dip pops to target"
        pool._update_lanes(1, "SERIAL_MEMORY")
        assert len(pool.lanes) == 1, "real memory pressure pops at once"
        pool._update_lanes(3, "ADAPTIVE")
        assert len(pool.lanes) == 3
    finally:
        pool.close()


def test_witness_first_single_lane(monkeypatch):
    delays = {"a0": 0.20, "a1": 0.01, "a2": 0.01, "a3": 0.01}
    pool, events, spawned = _make_pool(monkeypatch, delays)
    try:
        got = _run(pool, _assets("a0", "a1", "a2", "a3"))
    finally:
        pool.close()
    assert [a.asset_id for a, _ in got] == ["a0", "a1", "a2", "a3"]
    sends = {e[1]: e[-1] for e in events if e[0] == "send"}
    ready = {e[1]: e[-1] for e in events if e[0] == "result-ready"}
    # Nothing after the witness was sent before the witness result arrived,
    # and the extra lanes were only spawned after that result. Event order
    # (not timestamps: time.monotonic() is millisecond-quantized on this
    # Windows host, so events in the same tick compare equal) proves it.
    order = [(kind, seq) for kind, seq, *_ in events]
    ready_pos = order.index(("result-ready", 0))
    assert all(order.index(("send", seq)) > ready_pos for seq in (1, 2, 3))
    assert len(spawned) == 3
    assert spawned[1] >= ready[0] and spawned[2] >= ready[0]


def test_lane_error_yields_none_without_losing_assets(monkeypatch):
    delays = {"a0": 0.01, "a1": 0.02, "a2": 0.30, "a3": 0.30}
    pool, _, _ = _make_pool(monkeypatch, delays, fail_ids={"a1"})
    try:
        got = _run(pool, _assets("a0", "a1", "a2", "a3"))
    finally:
        pool.close()
    assert [a.asset_id for a, _ in got] == ["a0", "a1", "a2", "a3"]
    assert got[0][1] is not None
    assert all(result is None for _, result in got[1:])
    assert pool.disabled is True


def test_reorder_buffer_is_bounded(monkeypatch):
    delays = {"a0": 0.01, "a1": 1.00}
    delays.update({f"a{i}": 0.02 for i in range(2, 10)})
    pool, events, _ = _make_pool(monkeypatch, delays)
    pool.REORDER_CAP = 4
    try:
        got = _run(pool, _assets(*[f"a{i}" for i in range(10)]))
    finally:
        pool.close()
    assert [a.asset_id for a, _ in got] == [f"a{i}" for i in range(10)]
    sends = {e[1]: e[-1] for e in events if e[0] == "send"}
    ready = {e[1]: e[-1] for e in events if e[0] == "result-ready"}
    sent_before_slow = sum(1 for t in sends.values() if t < ready[1])
    # Without the cap all 10 would be dispatched while a1 runs; the cap
    # (4 outstanding) holds dispatch at 4-5 sends until a1 is yielded.
    assert 4 <= sent_before_slow <= 5
    assert len(sends) == 10


def test_pool_stays_continuous_across_batches(monkeypatch):
    delays = {"a0": 0.01, "a1": 0.01, "a2": 0.01, "a3": 0.01}
    pool, _, spawned = _make_pool(monkeypatch, delays)
    try:
        first = _run(pool, _assets("a0", "a1"))
        second = _run(pool, _assets("a2", "a3"))
    finally:
        pool.close()
    assert [a.asset_id for a, _ in first] == ["a0", "a1"]
    assert [a.asset_id for a, _ in second] == ["a2", "a3"]
    assert all(result is not None for _, result in first + second)
    # The dispatcher (and its lanes) survived the batch boundary: no respawn.
    assert len(spawned) == 3
