"""CM04: cache correctness, source safety, and bounded resident memory."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from otis_culling.media.thumbnail_cache import CacheKey, ThumbnailCache
from otis_culling.media.thumbnail_service import ThumbnailService


def _photo(path: Path, color=(180, 45, 30)):
    Image.new("RGB", (180, 120), color).save(path, format="JPEG")
    return SimpleNamespace(asset_id=path.stem, path=path)


def test_first_thumbnail_miss_second_hit_and_source_is_unchanged(tmp_path):
    root = tmp_path / "photos"
    root.mkdir()
    asset = _photo(root / "a.jpg")
    cache = ThumbnailCache(tmp_path / "cache")
    service = ThumbnailService(cache)
    before = asset.path.read_bytes()
    first = service.get(asset, 256)
    again = service.get(asset, 256)
    assert first.png and not first.cache_hit
    assert again.png == first.png and again.cache_hit
    assert Image.open(BytesIO(first.png)).size == (180, 120)
    assert asset.path.read_bytes() == before
    assert not list(root.glob("*.tmp"))


def test_corrupt_disk_blob_is_rebuilt_and_other_asset_remains_cached(tmp_path):
    a = _photo(tmp_path / "a.jpg", (20, 40, 70))
    b = _photo(tmp_path / "b.jpg", (90, 40, 70))
    cache = ThumbnailCache(tmp_path / "cache")
    service = ThumbnailService(cache)
    first_a = service.get(a, 256)
    first_b = service.get(b, 256)
    cache.clear_memory()
    cache.file_for(first_a.key).write_bytes(b"not-a-png")
    assert service.get(b, 256).cache_hit
    rebuilt = service.get(a, 256)
    assert rebuilt.png and not rebuilt.cache_hit
    assert rebuilt.png == first_a.png
    assert first_b.key != rebuilt.key


def test_cache_keys_include_orientation_icc_and_decoder_version():
    common = dict(asset_id="A", source_path="C:/photos/a.jpg", size_bytes=14,
                  mtime_ns=123, size=256)
    plain = CacheKey(**common, exif_orientation=1, icc_hash="", decoder_version="v1")
    rotated = CacheKey(**common, exif_orientation=6, icc_hash="", decoder_version="v1")
    icc = CacheKey(**common, exif_orientation=1, icc_hash="profile", decoder_version="v1")
    new_decoder = CacheKey(**common, exif_orientation=1, icc_hash="", decoder_version="v2")
    assert len({x.digest for x in (plain, rotated, icc, new_decoder)}) == 4


def test_memory_lru_bound_and_disk_persistence(tmp_path):
    cache = ThumbnailCache(tmp_path / "cache", max_memory_bytes=6000,
                           max_disk_bytes=1024 * 1024)
    service = ThumbnailService(cache)
    records = [_photo(tmp_path / f"f{i}.jpg", (i * 12, i * 14, 80))
               for i in range(15)]
    for item in records:
        assert service.get(item, 256).png
        assert cache.memory_bytes <= 6000
    cache.clear_memory()
    assert service.get(records[0], 256).cache_hit
