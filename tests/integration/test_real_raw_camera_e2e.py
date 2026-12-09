"""CM03 RAW camera E2E, same-source JPG/RAW/XMP family and RAW-only path.

All file writes are in pytest tmp_path, never in CC0 fixture storage.
"""
import os
from pathlib import Path
import shutil
from hashlib import sha256

from PIL import Image
import pytest
from otis_culling.domain.contracts import SourceRoot,SourceRoots,SourceMode
from otis_culling.sources.scanner import SourceScanner,ScanOptions
from otis_culling.sources.compat import to_legacy_assets
from otis_culling.core import CullingSettings
from otis_culling.engine import analyze_folder


CC0=Path(__file__).resolve().parents[2]/".superpowers"/"cc0_camera_raw"


def test_real_canon_cr3_preview_analysis_and_cross_root_family(tmp_path):
    fixture=CC0/"Canon-EOS-R.CR3"
    if not fixture.is_file():
        pytest.skip("CC0 official CR3 fixture unavailable")
    jpg=tmp_path/"jpg"
    raw=tmp_path/"raw"
    jpg.mkdir()
    raw.mkdir()
    cr3=raw/"Canon-EOS-R.CR3"
    shutil.copy2(fixture,cr3)
    sidecar=raw/"Canon-EOS-R.XMP"
    sidecar.write_bytes(b"<test>safe CC0 camera metadata</test>")
    photo=jpg/"Canon-EOS-R.JPG"
    Image.new("RGB",(220,150),(80,130,185)).save(photo)
    for path in (cr3,sidecar):
        timestamp=photo.stat().st_mtime
        os.utime(path,(timestamp,timestamp))
    originals={p:sha256(p.read_bytes()).hexdigest()
               for p in (photo,cr3,sidecar)}
    roots=SourceRoots(
        jpg_root=SourceRoot("cc0-jpg",jpg,"JPG"),
        raw_root=SourceRoot("cc0-raw",raw,"RAW"),
        mode=SourceMode.JPG_PLUS_RAW,
    )
    report=SourceScanner().scan(roots,ScanOptions())
    logical=to_legacy_assets(report,roots)
    assert len(logical)==1,[(x.path.name,x.companions) for x in logical]
    assert logical[0].path==photo
    assert {p.name for p in logical[0].companions}=={
        "Canon-EOS-R.CR3","Canon-EOS-R.XMP"
    }
    # Analyze actual RAW as primary in a separate RAW-only run.
    raw_roots=SourceRoots(raw_root=SourceRoot("cc0-raw",raw,"RAW"),
                         mode=SourceMode.RAW_ONLY)
    raw_report=SourceScanner().scan(raw_roots,ScanOptions())
    raw_assets=to_legacy_assets(raw_report,raw_roots)
    assert len(raw_assets)==1
    assert raw_assets[0].media_type=="RAW"
    measured=analyze_folder(
        raw,CullingSettings(source_mode="RAW_ONLY",duplicate_sensitivity=0),
        assets_override=raw_assets,
        face_analyzer=None,
    )
    assert len(measured)==1
    assert measured[0].status=="OK",measured[0].diagnostics
    assert measured[0].thumbnail_png.startswith(b"\x89PNG")
    assert measured[0].sharpness is not None
    assert all(sha256(path.read_bytes()).hexdigest()==digest
               for path,digest in originals.items())
