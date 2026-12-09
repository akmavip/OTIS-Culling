"""Non-Qt witnesses for V11.2 preview identity and cache reuse."""
from io import BytesIO
import os
from types import SimpleNamespace

import numpy as np
from PIL import Image

from otis_culling import analysis
from otis_culling.media.thumbnail_cache import ThumbnailCache
from otis_culling.media.thumbnail_service import ThumbnailService
from otis_culling.sources.fingerprints import capture_source_fingerprints


def _raw_row(tmp_path):
    source = tmp_path / "photo.arw"
    companion = tmp_path / "photo.jpg"
    source.write_bytes(b"synthetic RAW")
    companion.write_bytes(b"companion")
    asset = SimpleNamespace(asset_id="photo", path=source, companions=(companion,))
    return SimpleNamespace(asset=asset, source_fingerprints=capture_source_fingerprints((source, companion)))


def _png():
    stream = BytesIO()
    Image.new("RGB", (32, 24), "red").save(stream, format="PNG")
    return stream.getvalue()


def test_history_reuses_analysis_bytes_and_verifies_entire_family(tmp_path, monkeypatch):
    row = _raw_row(tmp_path)
    cache = ThumbnailCache(tmp_path / "cache")
    service = ThumbnailService(cache)
    fingerprint = row.source_fingerprints[str(row.asset.path)]
    blob = _png()
    service.save_analysis(row.asset, fingerprint, blob)
    cache.clear_memory()
    assert service.get_analysis(row.asset, fingerprint) == blob
    assert service.get_analysis(row.asset, fingerprint, direct=True) is None

    def no_decode(*args, **kwargs):
        raise AssertionError("a verified hit must not decode RAW")

    monkeypatch.setattr(analysis, "load_rgb", no_decode)
    from otis_culling.media import thumbnail_service

    hash_calls = []

    def count_hash(paths, should_cancel):
        hash_calls.append(tuple(paths))
        return capture_source_fingerprints(paths, should_cancel)

    monkeypatch.setattr(thumbnail_service, "capture_source_fingerprints", count_hash)
    cache.clear_memory()
    result = service.get_verified(row)
    assert result.cache_hit and result.png == blob
    assert hash_calls == [(row.asset.path, *row.asset.companions)]

    companion = row.asset.companions[0]
    before = companion.stat()
    companion.write_bytes(b"COMPANION")
    os.utime(companion, ns=(before.st_atime_ns, before.st_mtime_ns))
    stale = service.get_verified(row)
    assert stale.png is None and stale.diagnostic == "SOURCE_STALE"


def test_raw_miss_then_disk_hit_and_preview_failure(tmp_path, monkeypatch):
    row = _raw_row(tmp_path)
    calls = []

    def decode(path, max_side=1600):
        calls.append((path, max_side))
        return np.zeros((24, 32, 3), dtype=np.uint8)

    monkeypatch.setattr(analysis, "load_rgb", decode)
    cache = ThumbnailCache(tmp_path / "cache")
    service = ThumbnailService(cache)
    first = service.get_verified(row)
    assert first.png and not first.cache_hit
    cache.clear_memory()
    second = service.get_verified(row)
    assert second.cache_hit and second.png == first.png
    assert calls == [(row.asset.path, 256)]

    cache = ThumbnailCache(tmp_path / "other-cache")
    service = ThumbnailService(cache)

    def unavailable(*args, **kwargs):
        raise analysis.UnsupportedRawPreview("RAW_PREVIEW_UNAVAILABLE:synthetic")

    monkeypatch.setattr(analysis, "load_rgb", unavailable)
    result = service.get_verified(row)
    assert result.png is None and result.diagnostic.startswith("RAW_PREVIEW_UNAVAILABLE")
    row.asset.path.unlink()
    assert service.get_verified(row).diagnostic == "SOURCE_STALE"


def test_cold_analysis_publishes_exact_thumbnail_for_history(tmp_path, monkeypatch):
    from otis_culling import engine
    from otis_culling.core import CullingSettings, PhotoAsset
    from otis_culling.models import variant_landmarks

    path = tmp_path / "analysis.arw"
    path.write_bytes(b"synthetic RAW")
    asset = PhotoAsset("analyzed", path, tmp_path, path.name, media_type="RAW")
    frame = np.arange(128 * 96 * 3, dtype=np.uint8).reshape(96, 128, 3)
    cache = ThumbnailCache(tmp_path / "cache")
    service = ThumbnailService(cache)
    monkeypatch.setattr(engine, "ThumbnailService", lambda: service)
    monkeypatch.setattr(engine, "load_rgb", lambda path: frame)
    monkeypatch.setattr(variant_landmarks, "measure_variants", lambda *args, **kwargs: None)

    record = engine.analyze_asset(asset, CullingSettings(workflow_version=3), force_cold=True)
    assert record.status == "OK", record.diagnostics
    assert record.thumbnail_png == engine._make_thumbnail(frame)
    cache.clear_memory()
    history = service.get_verified(record)
    assert history.cache_hit and history.png == record.thumbnail_png
