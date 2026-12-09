"""CM03: scanned real RAW camera files retain identity and source integrity."""
from pathlib import Path
import pytest
from otis_culling.sources.scanner import SourceScanner,ScanOptions
from otis_culling.domain.contracts import SourceRoots,SourceRoot,SourceMode


ROOT=Path(__file__).resolve().parents[2]/".superpowers"/"cc0_camera_raw"


def test_scanner_discovers_cc0_cr2_cr3_dng_with_separate_assets():
    if not all((ROOT/name).is_file() for name in (
        "Canon-EOS-R.CR3","Canon-5D-Mark-IV.CR2","Ricoh-GR-III.DNG",
        "Nikon-Z6.NEF","Sony-a7III.ARW","Fujifilm-X-T4.RAF"
    )):
        pytest.skip("CC0 RAW fixtures not available")
    roots=SourceRoots(raw_root=SourceRoot("cc0-raw",ROOT,"RAW"),
                      mode=SourceMode.RAW_ONLY)
    report=SourceScanner().scan(roots,ScanOptions())
    assert len(report.assets)>=6
    paths={asset.source_path.name for asset in report.assets}
    assert {"Canon-EOS-R.CR3","Canon-5D-Mark-IV.CR2","Ricoh-GR-III.DNG",
            "Nikon-Z6.NEF","Sony-a7III.ARW","Fujifilm-X-T4.RAF"}.issubset(paths)
    assert len({asset.asset_id for asset in report.assets})==len(report.assets)
