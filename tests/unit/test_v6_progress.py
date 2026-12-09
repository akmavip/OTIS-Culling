"""Fast V6 progress checks with real controller inputs and no GUI."""
from types import SimpleNamespace

import pytest

from otis_culling.desktop.progress_page import LiveProgressController, ProgressCadence, progress_value
from otis_culling.workflows.events import ActivePipelineClock, RunPhase, progress_outcome


class Clock:
    now = 0.

    def __call__(self):
        return self.now


@pytest.mark.parametrize("count,wanted", [(0, None), (1, 1.), (19, 1.), (20, 1.), (21, 20 / 21)])
def test_last_twenty_valid_completions(count, wanted):
    progress = LiveProgressController()
    progress.phase(RunPhase.ANALYZING)
    for i in range(1, count + 1):
        progress.record_sample(str(i), i - 1, 22. if i == 21 else i, "VALID", "INFERENCE")
    assert progress.analyzed == count
    assert progress.successful == count
    if wanted is None:
        assert progress.speed_per_second is None
    else:
        assert progress.speed_per_second == pytest.approx(wanted)
    assert progress.eta_seconds is None
    assert "đang xác định tổng" in progress.label


def test_parallel_jobs_retry_errors_and_manifest_invalidation():
    progress = LiveProgressController()
    progress.phase(RunPhase.ANALYZING)
    for i in range(4):
        progress.record_sample(str(i), 0., 2., "VALID", "INFERENCE")
    progress.record_sample("0", 3., 4., "VALID", "CACHE")
    assert progress.analyzed == progress.successful == 4
    assert progress.speed_per_second == 2.
    assert progress.sample_origin == "INFERENCE"
    progress.record_sample("1", 3., 4., "SOURCE_ERROR", "UNKNOWN")
    progress.record_sample("unreadable", 4., 5., "TECHNICAL", "UNKNOWN")
    assert progress.analyzed == 5
    assert progress.successful == 3 and progress.speed_per_second == 1.5
    progress.reconcile_manifest(("0", "1", "2", "unreadable", "missing"))
    assert progress.total == 5 and progress.analyzed == 4
    assert progress.successful == 2 and progress.speed_per_second == 1.
    assert "4/5" in progress.label


def test_invalidation_restores_previous_window_boundary():
    p = LiveProgressController()
    p.phase(RunPhase.ANALYZING)
    for i in range(1, 23):
        p.record_sample(str(i), i - 1, i, "VALID", "INFERENCE")
    p.record_sample("21", 23., 24., "TECHNICAL", "UNKNOWN")
    assert p.analyzed == 22 and p.successful == 21
    assert p.speed_per_second == pytest.approx(20 / 21)


@pytest.mark.parametrize("origins,remaining,expected", [
    (["INFERENCE"] * 4, "INFERENCE", 5.),
    (["CACHE"] * 4, "UNKNOWN", None),
    (["UNKNOWN"] * 4, "INFERENCE", None),
    (["INFERENCE", "CACHE", "INFERENCE", "INFERENCE"], "INFERENCE", None),
])
def test_eta_requires_matching_measured_origin(origins, remaining, expected):
    p = LiveProgressController()
    p.phase(RunPhase.ANALYZING)
    p.set_remaining_origin(remaining)
    for index, origin in enumerate(origins):
        p.record_sample(str(index), 0., 2., "VALID", origin)
    assert p.eta_seconds is None
    p.set_total(14)
    assert p.speed_per_second == 2.
    assert p.eta_seconds == expected
    p.phase(RunPhase.GROUPING)
    assert p.eta_seconds is None and p.speed_per_second is None


def test_pause_excludes_only_wall_time_when_all_workers_wait():
    clock = Clock()
    pipeline = ActivePipelineClock(clock)
    pipeline.join("scan")
    pipeline.join("analyze")
    clock.now = 1.
    pipeline.set_waiting("scan", True)
    clock.now = 3.
    assert pipeline.now() == 3.
    pipeline.set_waiting("analyze", True)
    clock.now = 6.
    assert pipeline.now() == 3.
    pipeline.set_waiting("analyze", False)
    clock.now = 8.
    pipeline.leave("scan")
    assert pipeline.now() == 5.


def test_render_cadence_consumes_only_dirty_events_and_forces_transitions():
    clock = Clock()
    cadence = ProgressCadence(clock)
    assert cadence.delay_ms() is None
    cadence.mark_dirty()
    assert cadence.delay_ms() == 2000
    clock.now = 1.9
    assert cadence.take() == (False, False)
    clock.now = 2.
    assert cadence.take() == (True, False)
    assert cadence.take() == (False, False)
    clock.now = 5.
    assert cadence.take() == (False, True)
    assert cadence.delay_ms() is None
    assert cadence.take(force=True) == (True, True)


def test_single_decimal_and_durable_save_gate():
    p = LiveProgressController()
    p.phase(RunPhase.ANALYZING, total=0)
    assert p.percent == 5. and p.eta_seconds is None
    p.set_total(3)
    p.record_sample("a", 0., 1., "VALID", "INFERENCE")
    assert progress_value(p.percent) == 317
    p.phase(RunPhase.GROUPING)
    p.group_advance(5, 5)
    assert p.percent == 99. and p.eta_seconds is None
    p.phase(RunPhase.SAVING)
    p.phase(RunPhase.FAILED)
    assert p.percent < 100. and p.eta_seconds is None
    p.phase(RunPhase.SAVING)
    p.complete()
    assert progress_value(p.percent) == 1000 and p.current_phase == RunPhase.COMPLETE


@pytest.mark.parametrize("policy,status,pair,evidence,wanted", [
    ("keep", "OK", False, "VALID", "VALID"),
    ("review", "OK", False, "UNKNOWN", "VALID"),
    ("reject", "OK", False, "VALID", "VALID"),
    ("technical", "OK", False, "FAILED", "TECHNICAL"),
    ("keep", "OK", True, "VALID", "SOURCE_ERROR"),
    ("keep", "UNREADABLE", False, "FAILED", "TECHNICAL"),
])
def test_outcome_counts_valid_processing_before_manual_override(policy, status, pair, evidence, wanted):
    row = SimpleNamespace(
        status=status, phash=b"measurement", asset=SimpleNamespace(pair_conflict=pair),
        decision=SimpleNamespace(issues=set(), override=True), diagnostics=[],
        quality_evidence={"policy_result": {"action": policy}, "raw_evidence_v5": {"state": evidence}},
    )
    assert progress_outcome(row) == wanted


def test_stream_publishes_early_and_counts_canonical_manifest_once(tmp_path, monkeypatch):
    import numpy as np

    from otis_culling import engine
    from otis_culling.core import CullingSettings
    from otis_culling.workflows.stream_analysis import analyze_stream, source_roots

    (tmp_path / "early.jpg").write_bytes(b"synthetic source bytes")
    (tmp_path / "orphan.CR3").write_bytes(b"synthetic RAW bytes")
    clock = Clock()
    p = LiveProgressController()
    p.phase(RunPhase.ANALYZING)
    telemetry = []
    totals_before_manifest = []

    def decode(_):
        clock.now += 1.
        return np.full((64, 80, 3), 120, dtype=np.uint8)

    def sample(event):
        telemetry.append(event)
        p.record_sample(*event)

    def manifest(assets, _diagnostics):
        totals_before_manifest.append((p.analyzed, p.total))
        p.reconcile_manifest(asset.asset_id for asset in assets)

    monkeypatch.setattr(engine, "load_rgb", decode)
    options = CullingSettings(eye_sensitivity=0, blur_sensitivity=0, duplicate_sensitivity=0)
    roots = source_roots(tmp_path, None, "JPG_PLUS_RAW")
    rows = analyze_stream(roots, options, on_sample=sample, on_manifest=manifest,
                          progress_clock=ActivePipelineClock(clock))
    assert totals_before_manifest == [(1, None)]
    assert len(telemetry) == p.analyzed == p.total == len(rows) == 2
    assert {event[0] for event in telemetry} == {row.asset.asset_id for row in rows}
    assert all(start < end and origin == "INFERENCE" for _, start, end, _, origin in telemetry)


def test_scan_reports_exact_total_while_scoring_is_still_in_progress(tmp_path, monkeypatch):
    from threading import Event

    import numpy as np

    from otis_culling import engine
    from otis_culling.core import CullingSettings
    from otis_culling.sources.scanner import SourceScanner
    from otis_culling.workflows.stream_analysis import analyze_stream, source_roots

    class SmallBatches(SourceScanner):
        def scan(self, roots, options, token, *, on_batch):
            return super().scan(roots, options, token, on_batch=on_batch, batch_size=1)

    for index in range(6):
        (tmp_path / f"{index}.jpg").write_bytes(b"synthetic source bytes")
    clock = Clock()
    progress = LiveProgressController()
    progress.phase(RunPhase.ANALYZING)
    progress.set_remaining_origin("INFERENCE")
    discovered = Event()
    confirmed_ids = []
    first_sample = []

    def complete(asset_ids):
        confirmed_ids.extend(asset_ids)
        discovered.set()

    def decode(_):
        if clock.now == 0.:
            assert discovered.wait(2), "scanner could not finish while the first image was scoring"
        clock.now += 1.
        return np.full((64, 80, 3), 120, dtype=np.uint8)

    def sample(event):
        if not first_sample:
            progress.confirm_manifest(confirmed_ids)
            assert progress.total == 6 and progress.analyzed == 0
        progress.record_sample(*event)
        if not first_sample:
            first_sample.append((progress.analyzed, progress.speed_per_second, progress.eta_seconds))

    monkeypatch.setattr(engine, "load_rgb", decode)
    options = CullingSettings(eye_sensitivity=0, blur_sensitivity=0, duplicate_sensitivity=0)
    roots = source_roots(tmp_path, None, "JPG_PLUS_RAW")
    def reconcile(assets, _diagnostics):
        progress.reconcile_manifest(asset.asset_id for asset in assets)

    rows = analyze_stream(roots, options, scanner=SmallBatches(), on_sample=sample, on_manifest=reconcile,
                          on_discovery_complete=complete, progress_clock=ActivePipelineClock(clock))
    assert first_sample == [(1, 1., 5.)]
    assert progress.analyzed == progress.total == len(rows) == 6
    assert set(confirmed_ids) == {row.asset.asset_id for row in rows}
    assert progress.eta_seconds is None


def test_fresh_analysis_forecast_uses_observed_throughput_after_confirmed_total():
    from otis_culling.desktop.progress_page import measurement_text

    p = LiveProgressController()
    p.phase(RunPhase.ANALYZING)
    p.record_sample("a", 0., 1., "VALID", "CACHE")
    p.record_sample("b", 1., 2., "VALID", "INFERENCE")
    p.allow_eta_forecast = True
    assert p.analysis_eta() == (None, False)
    p.confirm_manifest(("a", "b", "c", "d", "e"))
    assert p.analysis_eta() == (None, False)
    p.record_sample("c", 2., 5., "VALID", "INFERENCE")
    assert p.eta_seconds is None
    assert p.sample_origin == "MIXED"
    assert p.speed_per_second == pytest.approx(3 / 5)
    assert p.analysis_eta() == (4., True)
    eta, approximate = p.analysis_eta()
    assert measurement_text(p.speed_per_second, eta, p.sample_origin, approximate_eta=approximate) == (
        "Tốc độ 1,7 giây/ảnh (mẫu hỗn hợp) · Phân tích còn khoảng 4 giây"
    )
    p.allow_eta_forecast = False
    assert p.analysis_eta() == (None, False)
    p.allow_eta_forecast = True
    p.record_sample("d", 5., 6., "VALID", "INFERENCE")
    p.record_sample("e", 6., 7., "VALID", "INFERENCE")
    assert p.analysis_eta() == (None, False)
    p.phase(RunPhase.GROUPING)
    assert p.analysis_eta() == (None, False)
