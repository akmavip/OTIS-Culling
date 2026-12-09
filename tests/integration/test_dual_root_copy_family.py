"""CM15: two independent roots publish under distinct paths without source changes."""
from hashlib import sha256
from pathlib import Path

from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.transfers.multi_root_copy import (
    prepare_dual_root_copy, VerifiedMultiRootCopyService
)


def test_cross_root_family_copy_keeps_jpg_raw_xmp_without_collision(tmp_path):
    jpg_root=tmp_path/"jpg"
    raw_root=tmp_path/"raw"
    for path in (jpg_root,raw_root):
        path.mkdir()
    jpg=jpg_root/"DSC001.JPG"
    raw=raw_root/"DSC001.CR3"
    xmp=raw_root/"DSC001.XMP"
    jpg.write_bytes(b"jpeg fixture")
    raw.write_bytes(b"raw fixture")
    xmp.write_bytes(b"xmp fixture")
    photo=PhotoAsset("photo",jpg,jpg_root,jpg.name,companions=(raw,xmp))
    rec=PhotoAnalysis(photo,PhotoDecision("photo"),status="OK")
    before={p:sha256(p.read_bytes()).hexdigest() for p in (jpg,raw,xmp)}
    plan=prepare_dual_root_copy(jpg_root,raw_root,tmp_path/"export",[rec])
    assert len(plan.members)==3
    assert {x.destination_path.relative_to(plan.dest_root).as_posix()
            for x in plan.members}=={
        "JPG/DSC001.JPG","RAW/DSC001.CR3","RAW/DSC001.XMP"
    }
    assert not (tmp_path/"export").exists()
    outcome=VerifiedMultiRootCopyService(tmp_path/"journal").commit(plan)
    assert outcome.status=="COMMITTED"
    from otis_culling.transfers.journal import read_events
    assert read_events(tmp_path/"journal", plan.tx_id)[-1]["stage"] == "COMMITTED"
    assert len(outcome.copied)==3
    assert all(sha256(source.read_bytes()).hexdigest()==digest
               for source,digest in before.items())
    assert (tmp_path/"export"/"JPG"/"DSC001.JPG").read_bytes()==jpg.read_bytes()
    assert (tmp_path/"export"/"RAW"/"DSC001.CR3").read_bytes()==raw.read_bytes()
    assert (tmp_path/"export"/"RAW"/"DSC001.XMP").read_bytes()==xmp.read_bytes()


def test_cross_root_missing_companion_blocks_before_any_copy(tmp_path):
    jpg_root=tmp_path/"jpg";raw_root=tmp_path/"raw"
    jpg_root.mkdir();raw_root.mkdir()
    jpg=jpg_root/"a.jpg";jpg.write_bytes(b"photo")
    companion=raw_root/"missing.cr3"
    rec=PhotoAnalysis(
        PhotoAsset("a",jpg,jpg_root,jpg.name,companions=(companion,)),
        PhotoDecision("a"),status="OK"
    )
    from otis_culling.transfers.preflight import TransferPreflightError
    try:
        prepare_dual_root_copy(jpg_root,raw_root,tmp_path/"out",[rec])
    except TransferPreflightError as exc:
        assert "MISSING" in str(exc)
    else:
        raise AssertionError("Expected missing companion preflight block")
    assert not (tmp_path/"out").exists()


def test_late_raw_companion_rejects_before_jpg_publication(tmp_path):
    jpg, raw = tmp_path/"jpg", tmp_path/"raw"
    jpg.mkdir()
    raw.mkdir()
    source, companion = jpg/"a.jpg", raw/"a.cr3"
    source.write_bytes(b"jpg")
    companion.write_bytes(b"raw")
    record = PhotoAnalysis(PhotoAsset("a", source, jpg, "a.jpg", companions=(companion,)),
                           PhotoDecision("a"))
    dest = tmp_path/"output"
    plan = prepare_dual_root_copy(jpg, raw, dest, [record])
    (raw/"a.xmp").write_bytes(b"new")
    outcome = VerifiedMultiRootCopyService(tmp_path/"journal").commit(plan)
    assert outcome.status == "ABORTED"
    assert not dest.exists()
