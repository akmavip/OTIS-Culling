"""Camera EXIF and Pillow's per-asset safety limits apply on both scan paths."""
from datetime import datetime, timezone
import os

from PIL import Image
import pytest

from otis_culling.analysis import scan_folder
from otis_culling.app import PreviewWorker
from otis_culling.domain.contracts import PhotoReadStatus, SourceRoot, SourceRoots
from otis_culling.sources.scanner import ScanOptions, SourceScanner


def test_original_camera_time_in_exif_subifd_precedes_modified_date(tmp_path):
    path = tmp_path / "capture.jpg"
    metadata = Image.Exif()
    metadata[306] = "2023:01:02 09:00:00"
    metadata[34665] = {36867: "2020:01:02 13:14:15", 36881: "+07:00"}
    Image.new("RGB", (16, 16)).save(path, exif=metadata)
    os.utime(path, (1700000000, 1700000000))
    expected = datetime(2020, 1, 2, 6, 14, 15, tzinfo=timezone.utc)
    before = path.read_bytes()
    assert scan_folder(tmp_path)[0].captured_at == expected.timestamp()
    roots = SourceRoots(jpg_root=SourceRoot("jpg", tmp_path, "JPG"))
    item, = SourceScanner().scan(roots, ScanOptions()).assets
    assert item.captured_at_utc == expected and item.timestamp_confidence == "EXIF"
    assert before == path.read_bytes()


@pytest.mark.parametrize("dual", [False, True])
def test_pixel_limit_marks_only_oversized_asset_in_native_preview(qapp, tmp_path, monkeypatch, dual):
    jpg = tmp_path / "jpg"
    jpg.mkdir()
    raw = tmp_path / "raw" if dual else None
    if raw:
        raw.mkdir()
    Image.new("RGB", (20, 20)).save(jpg / "oversized.jpg")
    Image.new("RGB", (4, 4)).save(jpg / "valid.jpg")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 128)
    originals = {p: p.read_bytes() for p in jpg.iterdir()}
    if dual:
        roots = SourceRoots(jpg_root=SourceRoot("jpg", jpg, "JPG"), raw_root=SourceRoot("raw", raw, "RAW"))
        assets = SourceScanner().scan(roots, ScanOptions()).assets
        assert {a.source_path.name: a.read_status for a in assets} == {
            "oversized.jpg": PhotoReadStatus.UNREADABLE, "valid.jpg": PhotoReadStatus.OK}
    worker = PreviewWorker(jpg, raw_folder=raw)
    rows = []
    worker.photo.connect(rows.append)
    worker.run()
    assert {r.asset.path.name: r.status for r in rows} == {"oversized.jpg": "UNREADABLE", "valid.jpg": "PENDING"}
    assert all(before == path.read_bytes() for path, before in originals.items())


def test_thumbnail_pixel_limit_is_a_typed_failure(tmp_path, monkeypatch):
    from otis_culling.core import PhotoAsset
    from otis_culling.media.thumbnail_service import ThumbnailService
    path = tmp_path / "too-large.jpg"
    Image.new("RGB", (20, 20)).save(path)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 128)
    result = ThumbnailService().get(PhotoAsset("large", path, tmp_path, path.name))
    assert result.png is None
    assert result.diagnostic == "THUMBNAIL_UNAVAILABLE:DecompressionBombError"
