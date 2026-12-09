"""CM04: different photo fingerprints and image orientation invalidate correctly."""
from __future__ import annotations

import os
from io import BytesIO
from types import SimpleNamespace
from PIL import Image

from otis_culling.media.thumbnail_cache import ThumbnailCache
from otis_culling.media.thumbnail_service import ThumbnailService


def _save(path, *, color=(180, 40, 20), orientation=1):
    im = Image.new("RGB", (120, 60), color)
    exif = im.getexif()
    exif[274] = orientation
    im.save(path, exif=exif)


def test_only_modified_photo_invalidates(tmp_path):
    a, b = tmp_path / "a.jpg", tmp_path / "b.jpg"
    _save(a)
    _save(b, color=(10, 150, 100))
    service = ThumbnailService(ThumbnailCache(tmp_path / "cache"))
    aa = SimpleNamespace(asset_id="a", path=a)
    bb = SimpleNamespace(asset_id="b", path=b)
    first_a = service.get(aa, 512)
    first_b = service.get(bb, 512)
    assert service.get(aa, 512).cache_hit
    _save(a, color=(80, 80, 210))
    stat = a.stat()
    os.utime(a, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1000000000))
    new_a = service.get(aa, 512)
    assert not new_a.cache_hit and new_a.key != first_a.key
    assert new_a.png != first_a.png
    assert service.get(bb, 512).cache_hit
    assert first_b.key == service.get(bb, 512).key


def test_exif_rotation_is_applied_and_part_of_cache_key(tmp_path):
    path = tmp_path / "rotated.jpg"
    _save(path, orientation=6)
    asset = SimpleNamespace(asset_id="rotated", path=path)
    service = ThumbnailService(ThumbnailCache(tmp_path / "cache"))
    rotated = service.get(asset, 256)
    assert Image.open(BytesIO(rotated.png)).size == (60, 120)
    _save(path, orientation=1)
    normal = service.get(asset, 256)
    assert normal.key != rotated.key
    assert Image.open(BytesIO(normal.png)).size == (120, 60)


def test_stale_source_stamp_not_reused(tmp_path):
    path = tmp_path / "a.jpg"
    _save(path)
    asset = SimpleNamespace(asset_id="a", path=path)
    service = ThumbnailService(ThumbnailCache(tmp_path / "cache"))
    first = service.get(asset, 256)
    path.unlink()
    missing = service.get(asset, 256)
    assert missing.png is None
    assert missing.diagnostic is not None
    assert first.png
