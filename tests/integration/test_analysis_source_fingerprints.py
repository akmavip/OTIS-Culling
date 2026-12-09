"""Decision-time physical-family evidence must survive source edits and relink."""
from hashlib import sha256
import os
from pathlib import Path
import shutil

from PIL import Image

from otis_culling.core import CullingSettings, PhotoAsset
from otis_culling.engine import analyze_folder
from otis_culling.storage.session_catalog import SessionCatalog


def family(tmp_path):
    root = tmp_path / "photos"
    root.mkdir()
    jpg, raw, xmp = (root / name for name in ("shot.jpg", "shot.cr3", "shot.xmp"))
    Image.new("RGB", (128, 128), (180, 100, 60)).save(jpg)
    raw.write_bytes(b"opaque physical RAW companion")
    xmp.write_bytes(b"<xmp>original metadata</xmp>")
    asset = PhotoAsset("shot", jpg, root, "shot.jpg", companions=(raw, xmp))
    expected = {
        str(path): {
            "size_bytes": path.stat().st_size,
            "mtime_ns": path.stat().st_mtime_ns,
            "sha256": sha256(path.read_bytes()).hexdigest(),
        } for path in (jpg, raw, xmp)
    }
    return root, asset, expected


def test_analysis_captures_all_physical_family_hashes_read_only(tmp_path):
    root, asset, expected = family(tmp_path)
    record = analyze_folder(
        root, CullingSettings(duplicate_sensitivity=0), assets_override=[asset]
    )[0]
    assert record.status == "OK"
    assert getattr(record, "source_fingerprints", {}) == expected
    assert {str(p): sha256(p.read_bytes()).hexdigest()
            for p in (asset.path, *asset.companions)} == {
                p: fingerprint["sha256"] for p, fingerprint in expected.items()
            }


def test_catalog_does_not_refresh_decision_hash_when_source_was_edited(tmp_path):
    root, asset, expected = family(tmp_path)
    record = analyze_folder(root, assets_override=[asset])[0]
    record.source_fingerprints = expected
    record.decision.set_manual(True)
    path = asset.companions[1]
    original_stat = path.stat()
    path.write_bytes(b"<xmp>replaced metadata</xmp>")
    os.utime(path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    assert sha256(path.read_bytes()).hexdigest() != expected[str(path)]["sha256"]
    catalog = SessionCatalog(tmp_path / "catalog.sqlite")
    entry = catalog.record_run(root, None, source_mode="JPG_PLUS_RAW", records=[record])
    catalog.connection.close()
    reopened = SessionCatalog(tmp_path / "catalog.sqlite")
    restored = reopened.load_run(entry.run_id)[0]
    assert restored.decision.override is True
    assert getattr(restored, "source_fingerprints", {}) == expected
    reopened.connection.close()


def test_relinked_snapshot_rekeys_original_hashes_without_rehashing(tmp_path):
    root, asset, expected = family(tmp_path)
    record = analyze_folder(root, assets_override=[asset])[0]
    record.source_fingerprints = expected
    catalog = SessionCatalog(tmp_path / "catalog.sqlite")
    entry = catalog.record_run(root, None, source_mode="JPG_PLUS_RAW", records=[record])
    replacement = tmp_path / "relinked"
    shutil.copytree(root, replacement, copy_function=shutil.copy2)
    shutil.rmtree(root)
    catalog.relink(entry.run_id, jpg_root=replacement)
    restored = catalog.load_run(entry.run_id)[0]
    expected_relinked = {
        str(replacement / Path(path).name): value for path, value in expected.items()
    }
    assert getattr(restored, "source_fingerprints", {}) == expected_relinked
    catalog.connection.close()
