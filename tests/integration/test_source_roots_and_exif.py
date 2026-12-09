"""CM03: two independent JPG/RAW roots, metadata and safe photo family identity."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import pytest
from PIL import Image


def _api():
    root = Path.cwd()
    assert (root / "src/otis_culling/sources/scanner.py").exists(), (
        "CM03 requires source scanner supporting independent JPG and RAW roots"
    )
    from otis_culling.domain.contracts import SourceRoot, SourceRoots, PhotoReadStatus
    from otis_culling.sources.scanner import SourceScanner, ScanOptions
    from otis_culling.sources.raw_decoder import RawDecoder
    return SourceRoot, SourceRoots, PhotoReadStatus, SourceScanner, ScanOptions, RawDecoder


def _photo(path: Path, color=(180, 60, 20), orientation=None, when=None, offset=None):
    img = Image.new("RGB", (55, 28), color)
    exif = Image.Exif()
    if orientation is not None: exif[274] = orientation
    if when is not None: exif[36867] = when
    if offset is not None: exif[36881] = offset
    img.save(path, exif=exif)


def _sha(root: Path):
    return {
        str(p.relative_to(root)): sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*") if p.is_file()
    }


def test_two_roots_companions_one_logical_jpg_and_unmodified_sources(tmp_path):
    SourceRoot, SourceRoots, _, Scanner, Options, _ = _api()
    jpg, raw = tmp_path / "jpg", tmp_path / "raw"
    jpg.mkdir(); raw.mkdir()
    _photo(jpg/"DSC0001.JPG")
    (raw/"DSC0001.CR3").write_bytes(b"synthetic-RAW-no-camera-decoder")
    (raw/"DSC0001.xmp").write_text("sidecar",encoding="utf-8")
    timestamp=(jpg/"DSC0001.JPG").stat().st_mtime
    for item in raw.iterdir():os.utime(item,(timestamp,timestamp))
    before=_sha(tmp_path)
    roots=SourceRoots(
        jpg_root=SourceRoot("jpg-2026",jpg,"JPG"),
        raw_root=SourceRoot("raw-2026",raw,"RAW"),
    )
    report=Scanner().scan(roots,Options())
    assert len(report.assets)==1
    assert report.assets[0].source_path.name=="DSC0001.JPG"
    assert report.assets[0].media_type=="JPG"
    assert len(report.pairing.families)==1
    assert set(report.pairing.families[0].member_paths)=={
        jpg/"DSC0001.JPG",raw/"DSC0001.CR3",raw/"DSC0001.xmp"
    }
    assert report.pairing.conflicts==()
    assert _sha(tmp_path)==before


def test_separate_roots_same_name_but_different_shoot_time_not_merged(tmp_path):
    SourceRoot, SourceRoots, _, Scanner, Options, _ = _api()
    jpg, raw=tmp_path/"jpg",tmp_path/"raw"
    jpg.mkdir();raw.mkdir()
    _photo(jpg/"DSC001.JPG")
    (raw/"DSC001.CR3").write_bytes(b"raw")
    os.utime(raw/"DSC001.CR3",(1000000000,1000000000))
    report=Scanner().scan(
        SourceRoots(jpg_root=SourceRoot("A",jpg,"JPG"),
                    raw_root=SourceRoot("B",raw,"RAW")),Options())
    assert len(report.assets)==2
    assert len(report.pairing.families)==2
    assert any("PAIR_TIME_CONFLICT" in message for message in report.pairing.conflicts)


def test_real_exif_datetime_with_timezone_and_orientation_is_extracted(tmp_path):
    SourceRoot, SourceRoots, _, Scanner, Options, _ = _api()
    source=tmp_path/"wedding";source.mkdir()
    _photo(source/"B.jpg",orientation=6,when="2026:10:11 13:45:00",offset="+07:00")
    report=Scanner().scan(SourceRoots(jpg_root=SourceRoot("j",source,"JPG")),Options())
    assert len(report.assets)==1
    item=report.assets[0]
    assert item.exif_orientation==6
    assert item.width==55 and item.height==28
    assert item.timestamp_confidence=="EXIF"
    assert item.captured_at_utc==datetime(2026,10,11,6,45,tzinfo=timezone.utc)


def test_uncertain_exif_timezone_is_labeled_not_treated_as_proven_utc(tmp_path):
    SourceRoot, SourceRoots, _, Scanner, Options, _ = _api()
    root=tmp_path/"shots";root.mkdir()
    _photo(root/"B.jpg",when="2026:10:11 13:45:00")
    report=Scanner().scan(SourceRoots(jpg_root=SourceRoot("j",root,"JPG")),Options())
    item=report.assets[0]
    assert item.timestamp_confidence=="FALLBACK_MTIME"
    assert item.captured_at_utc is not None
    assert item.captured_at_utc.tzinfo is not None


def test_raw_only_preserves_raw_even_when_decoder_cannot_read(tmp_path):
    SourceRoot, SourceRoots, _, Scanner, Options, Decoder = _api()
    root=tmp_path/"raw";root.mkdir()
    f=root/"DSC0001.CR3";f.write_bytes(b"synthetic-corrupt-raw")
    report=Scanner().scan(SourceRoots(raw_root=SourceRoot("r",root,"RAW"),mode="RAW_ONLY"),Options())
    assert len(report.assets)==1
    assert report.assets[0].source_path==f
    result=Decoder().decode_preview(f,max_side=512)
    assert result.code in ("RAW_UNSUPPORTED", "RAW_DECODE_FAILED")
    assert f.read_bytes()==b"synthetic-corrupt-raw"


def test_recursive_off_and_unicode_path_and_corrupt_jpg_kept(tmp_path):
    SourceRoot, SourceRoots, ReadStatus, Scanner, Options, _ = _api()
    root=tmp_path/"Đám cưới Tùng";root.mkdir()
    nested=root/"lễ gia tiên";nested.mkdir()
    _photo(root/"ảnh số 1.jpg")
    (root/"broken.jpg").write_bytes(b"not-a-jpg")
    _photo(nested/"other.jpg")
    roots=SourceRoots(jpg_root=SourceRoot("u",root,"JPG"))
    report=Scanner().scan(roots,Options(recursive=False))
    assert len(report.assets)==2
    assert any(x.read_status==ReadStatus.UNREADABLE for x in report.assets)
    assert not any(x.relative_path.startswith("lễ gia tiên") for x in report.assets)


def test_gui_uses_two_independent_roots_for_both_preview_and_scoring(qtbot,tmp_path):
    from hashlib import sha256
    from otis_culling.app import MainWindow
    jpg,raw=tmp_path/"jpg",tmp_path/"raw"
    jpg.mkdir();raw.mkdir()
    _photo(jpg/"DSC101.JPG")
    companion=raw/"DSC101.CR3";companion.write_bytes(b"synthetic camera file")
    timestamp=(jpg/"DSC101.JPG").stat().st_mtime
    os.utime(companion,(timestamp,timestamp))
    source_hashes={p:sha256(p.read_bytes()).hexdigest() for p in (jpg/"DSC101.JPG",companion)}
    win=MainWindow(data_dir=tmp_path/"private_store")
    qtbot.addWidget(win)
    assert hasattr(win,"raw_folder_button")
    win.set_source_folder(jpg)
    qtbot.waitUntil(lambda:win.preview_complete,timeout=30000)
    win.set_raw_folder(raw)
    qtbot.waitUntil(lambda:win.preview_complete,timeout=30000)
    assert len(win.model.analyses)==1
    asset_before=win.model.analyses[0].asset
    assert companion in asset_before.companions
    win.start_analysis()
    qtbot.waitUntil(lambda:win.analysis_finished,timeout=60000)
    assert len(win.model.analyses)==1
    assert win.model.analyses[0].asset.asset_id==asset_before.asset_id
    assert companion in win.model.analyses[0].asset.companions
    assert all(sha256(path.read_bytes()).hexdigest()==digest for path,digest in source_hashes.items())


def test_gui_raw_only_uses_separate_raw_root_and_reports_bad_raw(qtbot,tmp_path):
    from otis_culling.app import MainWindow
    jpg,raw=tmp_path/"jpg",tmp_path/"raw"
    jpg.mkdir();raw.mkdir()
    _photo(jpg/"DSC102.JPG")
    (raw/"DSC102.CR3").write_bytes(b"not real RAW")
    win=MainWindow(data_dir=tmp_path/"private_store")
    qtbot.addWidget(win)
    win.set_source_folder(jpg)
    qtbot.waitUntil(lambda:win.preview_complete,timeout=30000)
    win.set_raw_folder(raw)
    qtbot.waitUntil(lambda:win.preview_complete,timeout=30000)
    win.mode.setCurrentIndex(1)
    qtbot.waitUntil(lambda:win.preview_complete,timeout=30000)
    assert len(win.model.analyses)==1
    assert win.model.analyses[0].asset.path.parent==raw
    win.start_analysis()
    qtbot.waitUntil(lambda:win.analysis_finished,timeout=60000)
    assert win.model.analyses[0].status=="UNSUPPORTED"
    assert win.keep_btn.text()=="Đạt 0"
