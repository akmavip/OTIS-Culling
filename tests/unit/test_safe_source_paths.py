"""CM03: case/Unicode/symlink root guards and timestamp-sensitive pairing."""
from pathlib import Path
import pytest
from PIL import Image


def _api():
    assert (Path.cwd()/"src/otis_culling/sources/scanner.py").is_file()
    from otis_culling.domain.contracts import SourceRoot, SourceRoots
    from otis_culling.sources.scanner import SourceScanner, ScanOptions
    return SourceRoot, SourceRoots, SourceScanner, ScanOptions


def test_nested_same_basenames_never_join_unrelated_events(tmp_path):
    Root, Roots, Scanner, Options = _api()
    root = tmp_path / "camera"
    (root / "eventA").mkdir(parents=True)
    (root / "eventB").mkdir()
    for sub in ("eventA", "eventB"):
        Image.new("RGB", (90, 40)).save(root / sub / "DSC0001.JPG")
    result = Scanner().scan(Roots(jpg_root=Root("j",root,"JPG")),Options())
    assert len(result.assets) == 2
    assert len(result.pairing.families) == 2
    assert all(len(f.member_paths) == 1 for f in result.pairing.families)


def test_unicode_and_casefold_collisions_are_reported_not_silently_overwritten(tmp_path):
    Root, Roots, Scanner, Options = _api()
    root = tmp_path / "Album";root.mkdir()
    Image.new("RGB",(22,44)).save(root/"Ảnh.JPG")
    Image.new("RGB",(33,55)).save(root/"ẢNH.jpg")
    if len(list(root.iterdir())) < 2:
        pytest.skip("NTFS case-insensitive directory cannot contain both case variants")
    result = Scanner().scan(Roots(jpg_root=Root("j",root,"JPG")),Options())
    assert any("CASEFOLD_COLLISION" in d for d in result.diagnostics)
    assert all(x.source_path.exists() for x in result.assets)


def test_reparse_or_symlink_folder_not_followed(tmp_path):
    Root, Roots, Scanner, Options = _api()
    source = tmp_path / "source";source.mkdir()
    elsewhere = tmp_path / "elsewhere";elsewhere.mkdir()
    Image.new("RGB",(8,8)).save(elsewhere/"outside.jpg")
    link = source / "external"
    try:
        link.symlink_to(elsewhere,target_is_directory=True)
    except OSError:
        pytest.skip("Creating symbolic links is restricted on this Windows account")
    report=Scanner().scan(Roots(jpg_root=Root("j",source,"JPG")),Options())
    assert not report.assets
    assert any("REPARSE_POINT_SKIPPED" in d for d in report.diagnostics)


def test_duplicate_root_id_is_rejected_without_scanning(tmp_path):
    Root, Roots, Scanner, Options = _api()
    a=tmp_path/"A";a.mkdir()
    b=tmp_path/"B";b.mkdir()
    with pytest.raises(ValueError,match="DUPLICATE_ROOT_ID"):
        Scanner().scan(
            Roots(jpg_root=Root("same",a,"JPG"),raw_root=Root("same",b,"RAW")),
            Options(),
        )


def test_pairer_reports_ambiguous_jpg_casefold_family_without_silent_merge(tmp_path):
    from otis_culling.domain.contracts import PhotoAsset, SourceFingerprint
    from otis_culling.sources.pairing import RawPairer
    same_folder = tmp_path / "case-sensitive-fixture"
    shared = dict(
        root_id="root", media_type="JPG",
        fingerprint=SourceFingerprint(size_bytes=100, mtime_ns=12345),
    )
    one = PhotoAsset(asset_id="one", source_path=same_folder/"Ảnh.JPG",
                     relative_path="Ảnh.JPG", **shared)
    two = PhotoAsset(asset_id="two", source_path=same_folder/"ẢNH.jpg",
                     relative_path="ẢNH.jpg", **shared)
    result = RawPairer().pair([one, two])
    assert len(result.families) == 2
    assert {f.primary_asset_id for f in result.families} == {"one","two"}
    assert all(f.status == "PAIR_CONFLICT" for f in result.families)
    assert any("PAIR_DUPLICATE_STEM" in c for c in result.conflicts)
