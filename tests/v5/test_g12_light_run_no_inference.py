"""Full-benchmark light runs must fail closed before any real-photo measurement."""
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from otis_culling import engine
from otis_culling.core import CullingSettings, PhotoAsset
from otis_culling.models import health
from otis_culling.models.embeddings import EmbeddingAdapter
from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore
from otis_culling.workflows import stream_analysis
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.eval import run_folder as rf


@pytest.mark.parametrize("missing", ["raw", "key", "signature"])
def test_warm_miss_exits_real_stream_boundary_before_pixels_or_legacy(tmp_path, monkeypatch, missing):
    path = tmp_path / "synthetic.jpg"
    path.write_bytes(b"fingerprint only")
    asset = PhotoAsset("id", path, tmp_path, "synthetic.jpg")
    settings = snapshot_settings(CullingSettings(workflow_version=3), factory_snapshot("standard"))
    store = object.__new__(AnalysisCheckpointStore)
    store._measurement_signature = None if missing == "signature" else {"settings": {}}
    attempted = []
    monkeypatch.setattr(AnalysisCheckpointStore, "observation_key_for",
                        lambda *args: None if missing in {"key", "signature"} else "a" * 64)
    monkeypatch.setattr(AnalysisCheckpointStore, "get_observation", lambda *args: None)
    monkeypatch.setattr(AnalysisCheckpointStore, "get", lambda *args: attempted.append("legacy"))
    monkeypatch.setattr(engine, "load_rgb", lambda *args: attempted.append("decode"))
    measure = rf.Measurements()
    measure.run_kind = "warm"
    with ExitStack() as stack:
        measure.install(stack)
        with pytest.raises(RuntimeError, match="NEEDS_INFERENCE"):
            stream_analysis.analyze_asset(asset, settings, checkpoint_store=store, resume_cached=True)
    assert attempted == []
    assert measure.result([])["inference_calls"] == 0
    assert measure.result([])["light_failure"]


@pytest.mark.parametrize("kind", ["warm", "reclassify"])
def test_light_guard_allows_probe_then_blocks_real_embedding(monkeypatch, kind):
    physical = []
    monkeypatch.setattr(EmbeddingAdapter, "embed", lambda self, value: physical.append(value))
    adapter = object.__new__(EmbeddingAdapter)
    monkeypatch.setattr(health, "worker_health_provider", lambda *args: adapter.embed("probe"))
    measure = rf.Measurements()
    measure.run_kind = kind
    with ExitStack() as stack:
        measure.install(stack)
        health.worker_health_provider(None)
        with pytest.raises(RuntimeError, match="NEEDS_INFERENCE"):
            adapter.embed("real image")
    assert physical == ["probe"]
    counts = measure.result([])
    assert counts["inference_calls"] == 0
    assert counts["calls"]["probe_inference_embedding"] == 1
    assert counts["light_failure"]


def test_raw_coverage_counts_unique_source_files_and_rejects_incomplete_membership(monkeypatch):
    store = object.__new__(AnalysisCheckpointStore)
    monkeypatch.setattr(AnalysisCheckpointStore, "get_observation", lambda *args: object())
    measure = rf.Measurements()
    measure.run_kind = "warm"
    with ExitStack() as stack:
        measure.install(stack)
        for name in ("1/a.jpg", "1/a.jpg"):
            assert store.get_observation("key", SimpleNamespace(relative_path=name), {}) is not None
        first = measure.result([])
        assert first["cache_hits"] == 2
        assert first["raw_hit_files"] == ["1/a.jpg"]
        assert not rf.light_run_complete("warm", first, {"1/a.jpg", "1/b.jpg"})
        store.get_observation("other", SimpleNamespace(relative_path="1/b.jpg"), {})
        complete = measure.result([])
        assert rf.light_run_complete("warm", complete, {"1/a.jpg", "1/b.jpg"})
        assert not rf.light_run_complete("warm", dict(complete, inference_calls=1), {"1/a.jpg", "1/b.jpg"})


@pytest.mark.parametrize("mode,strategy", [("standard", "hard"), ("cautious", "none")])
def test_frozen_shipping_settings_expose_policy_and_reject_changed_variant_or_preset(mode, strategy):
    policy = factory_snapshot(mode)
    settings = asdict(snapshot_settings(CullingSettings(workflow_version=3), policy))
    frozen = rf.frozen_settings(settings, mode)
    assert frozen["variant_policy_version"] == 0
    assert frozen["quota_strategy"] == strategy
    assert frozen["moment_style"] == "balanced"
    settings["decision_policy"]["params"]["moment_style"] = "compact"
    with pytest.raises(ValueError):
        rf.frozen_settings(settings, mode)
    settings["decision_policy"]["params"]["moment_style"] = "balanced"
    settings["decision_policy"]["variant_policy_version"] = 1
    with pytest.raises(ValueError):
        rf.frozen_settings(settings, mode)
