"""Safe filename-family recognition for JPG/RAW/XMP; no source mutation."""
from pathlib import Path
from hashlib import sha256
import numpy as np
from PIL import Image

from otis_culling.analysis import scan_folder
from otis_culling.engine import analyze_folder
from otis_culling.core import CullingSettings


def _image(path: Path):
    rgb = np.zeros((40, 80, 3), dtype=np.uint8)
    rgb[:, :] = (120, 90, 40)
    Image.fromarray(rgb, "RGB").save(path)


def test_jpg_raw_xmp_family_is_one_logical_photo(tmp_path):
    _image(tmp_path / "DSC0001.JPG")
    raw = tmp_path / "DSC0001.CR3"
    raw.write_bytes(b"dummy raw sidecar - never process as extra photo")
    xmp = tmp_path / "DSC0001.xmp"
    xmp.write_text("sidecar", encoding="utf-8")
    _image(tmp_path / "DSC0002.jpg")
    assets = scan_folder(tmp_path, mode="JPG_PLUS_RAW")
    assert len(assets) == 2
    first = next(x for x in assets if x.path.name == "DSC0001.JPG")
    assert set(first.companions) == {raw, xmp}
    assert first.media_type == "JPG"
    assert set(x.path.name for x in assets) == {"DSC0001.JPG", "DSC0002.jpg"}


def test_raw_only_selects_raw_as_primary_without_mutating_originals(tmp_path):
    _image(tmp_path / "DSC0001.jpg")
    raw = tmp_path / "DSC0001.cr3"
    raw.write_bytes(b"test invalid raw")
    xmp = tmp_path / "DSC0001.xmp"
    xmp.write_bytes(b"xmp")
    expected = {p.name: sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()}
    selected = scan_folder(tmp_path, mode="RAW_ONLY")
    assert len(selected) == 1
    assert selected[0].path == raw
    assert set(selected[0].companions) == {tmp_path / "DSC0001.jpg", xmp}
    assert selected[0].media_type == "RAW"
    # The first-stage mini app can report unsupported RAW, but must not
    # silently ignore it as if the folder contained zero photos.
    results = analyze_folder(tmp_path, CullingSettings(source_mode="RAW_ONLY"))
    assert len(results) == 1
    assert results[0].asset.path == raw
    assert results[0].status in ("UNREADABLE", "UNSUPPORTED")
    assert {p.name: sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()} == expected


def test_raw_and_jpg_of_same_stem_in_different_folders_are_not_paired(tmp_path):
    a = tmp_path / "event_a"
    b = tmp_path / "event_b"
    a.mkdir()
    b.mkdir()
    _image(a / "DSC0001.jpg")
    (b / "DSC0001.cr3").write_bytes(b"raw from different event")
    assets = scan_folder(tmp_path, mode="JPG_PLUS_RAW")
    assert len(assets) == 2
    assert all(not x.companions for x in assets)


def test_unsupported_source_mode_rejected(tmp_path):
    _image(tmp_path / "photo.jpg")
    try:
        scan_folder(tmp_path, mode="UNKNOWN_MODE")
    except ValueError as exc:
        assert "SOURCE_MODE_UNSUPPORTED" in str(exc)
    else:
        raise AssertionError("unsupported source mode should not be silently ignored")


def test_window_raw_only_switch_filters_preview_without_touching_sources(qtbot, tmp_path):
    from otis_culling.app import MainWindow
    source = tmp_path / "camera"
    source.mkdir()
    _image(source / "IMG0001.jpg")
    raw = source / "IMG0001.cr3"
    raw.write_bytes(b"invalid raw fixture")
    before = {p.name: sha256(p.read_bytes()).hexdigest() for p in source.iterdir()}
    win = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(win)
    win.mode.setCurrentIndex(1)
    assert win.settings.source_mode == "RAW_ONLY"
    win.set_source_folder(source)
    qtbot.waitUntil(lambda: win.preview_complete, timeout=30000)
    assert len(win.model.analyses) == 1
    assert win.model.analyses[0].asset.path == raw
    assert win.model.analyses[0].asset.media_type == "RAW"
    assert win.keep_btn.text() == "Đạt 0"
    assert {p.name: sha256(p.read_bytes()).hexdigest() for p in source.iterdir()} == before
