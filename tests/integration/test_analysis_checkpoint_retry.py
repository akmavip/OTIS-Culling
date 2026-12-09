"""Durable partial metrics are reused only for unchanged, successfully analyzed families."""
from dataclasses import replace
from hashlib import sha256
import os
from threading import Event

from PIL import Image
from otis_culling import engine
from otis_culling.core import CullingSettings
from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore


class Provider:
    review_only = True
    model_diagnostic = None

    def __init__(self, fail_first=False):
        self.calls = 0
        self.fail_first = fail_first

    def analyze(self, rgb):
        self.calls += 1
        return {
            "eye_status": "UNKNOWN", "face_count": 0, "issues": [], "face_regions": [],
            "diagnostics": ["MODEL_WORKER_TIMEOUT"] if self.fail_first and self.calls == 1 else [],
        }


def fixtures(tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    for index in range(3):
        Image.new("RGB", (80, 60), (30 + index * 60, 90, 120)).save(source / f"{index}.jpg")
    first = source / "0.jpg"
    first.write_bytes(first.read_bytes() + b"A")
    return source


def store(tmp_path, source, settings=None, provider="test-provider"):
    return AnalysisCheckpointStore(tmp_path / "private" / "partial.db",
                                   source, None, settings or CullingSettings(), provider)


def hashes(source):
    return {p.name: sha256(p.read_bytes()).hexdigest() for p in source.iterdir()}


def test_cancelled_metrics_survive_restart_and_skip_successful_decoding(tmp_path, monkeypatch):
    source = fixtures(tmp_path)
    before = hashes(source)
    stop = Event()
    first = Provider()
    with store(tmp_path, source) as cache:
        partial = engine.analyze_folder(source, face_analyzer=first, checkpoint_store=cache,
                                        should_cancel=stop.is_set,
                                        on_photo=lambda *args: stop.set())
    assert len(partial) == first.calls == 1
    decoded = []
    original = engine.load_rgb
    monkeypatch.setattr(engine, "load_rgb", lambda path: (decoded.append(path.name), original(path))[1])
    again = Provider()
    with store(tmp_path, source) as cache:
        results = engine.analyze_folder(source, face_analyzer=again, checkpoint_store=cache,
                                        resume_cached=True)
    assert len(results) == 3
    assert again.calls == 2
    assert "0.jpg" not in decoded
    assert hashes(source) == before
    assert results[0].source_fingerprints == partial[0].source_fingerprints


def test_retry_reprocesses_failed_provider_only(tmp_path):
    source = fixtures(tmp_path)
    with store(tmp_path, source) as cache:
        original = engine.analyze_folder(source, face_analyzer=Provider(True), checkpoint_store=cache)
    assert "MODEL_WORKER_TIMEOUT" in original[0].diagnostics
    retry = Provider()
    with store(tmp_path, source) as cache:
        results = engine.analyze_folder(source, face_analyzer=retry, checkpoint_store=cache,
                                        resume_cached=True)
    assert retry.calls == 1
    assert all("MODEL_WORKER_TIMEOUT" not in row.diagnostics for row in results)


def test_same_size_same_mtime_changed_source_is_not_reused(tmp_path):
    source = fixtures(tmp_path)
    with store(tmp_path, source) as cache:
        engine.analyze_folder(source, face_analyzer=Provider(), checkpoint_store=cache)
    photo = source / "0.jpg"
    stat = photo.stat()
    data = photo.read_bytes()
    photo.write_bytes(data[:-1] + b"B")
    os.utime(photo, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert photo.stat().st_size == stat.st_size and photo.stat().st_mtime_ns == stat.st_mtime_ns
    retry = Provider()
    with store(tmp_path, source) as cache:
        engine.analyze_folder(source, face_analyzer=retry, checkpoint_store=cache, resume_cached=True)
    assert retry.calls == 1


def test_new_provider_or_analysis_settings_cannot_reuse_old_metrics(tmp_path):
    source = fixtures(tmp_path)
    with store(tmp_path, source) as cache:
        engine.analyze_folder(source, face_analyzer=Provider(), checkpoint_store=cache)
    retry = Provider()
    with store(tmp_path, source, provider="new-provider") as cache:
        engine.analyze_folder(source, face_analyzer=retry, checkpoint_store=cache, resume_cached=True)
    assert retry.calls == 3
    changed = Provider()
    with store(tmp_path, source, settings=replace(CullingSettings(), blur_sensitivity=0),
               provider="new-provider") as cache:
        engine.analyze_folder(source, face_analyzer=changed, checkpoint_store=cache, resume_cached=True)
    assert changed.calls == 3


def test_broken_cached_payload_regenerates_only_that_asset(tmp_path):
    source = fixtures(tmp_path)
    with store(tmp_path, source) as cache:
        results = engine.analyze_folder(source, face_analyzer=Provider(), checkpoint_store=cache)
        cache.connection.execute("UPDATE analysis_checkpoints SET payload_json='broken' WHERE asset_id=?",
                                 (results[0].asset.asset_id,))
    retry = Provider()
    with store(tmp_path, source) as cache:
        engine.analyze_folder(source, face_analyzer=retry, checkpoint_store=cache, resume_cached=True)
    assert retry.calls == 1
