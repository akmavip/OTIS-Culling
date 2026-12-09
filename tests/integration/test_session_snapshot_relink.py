"""CM13: lossless local run review snapshot and safe path relink."""
from pathlib import Path
from PIL import Image
import pytest

from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.storage.session_catalog import SessionCatalog


def _record(root):
    source=root/"portrait.jpg"
    Image.new("RGB",(80,60),(100,50,60)).save(source)
    asset=PhotoAsset(
        "asset1",source,root,source.name,80,60,
        captured_at=100,media_type="JPG"
    )
    decision=PhotoDecision(
        "asset1",issues={"BLUR","DUPLICATE"},
        auto_keep=False,override=True,
        reason_codes=["GROUP_NOT_SELECTED"],
        machine_rank=2,group_id="group-a"
    )
    result=PhotoAnalysis(asset,decision,status="OK")
    result.sharpness=15.0
    result.phash=b"\x12"*32
    result.face_regions=[(0.1,0.2,0.3,0.4)]
    result.thumbnail_png=b"large preview should not be stored in DB"
    return result


def test_session_snapshot_restores_decisions_and_metrics_without_photo_bytes(tmp_path):
    root=tmp_path/"photos";root.mkdir()
    record=_record(root)
    before=record.asset.path.read_bytes()
    db=tmp_path/"app"/"history.db"
    store=SessionCatalog(db)
    session=store.record_run(root,None,source_mode="JPG_PLUS_RAW",records=[record])
    store.close()
    assert b"large preview should not be stored" not in db.read_bytes()
    assert record.asset.path.read_bytes()==before
    store=SessionCatalog(db)
    restored=store.load_run(session.run_id)
    assert len(restored)==1
    rec=restored[0]
    assert rec.asset.path==record.asset.path
    assert rec.decision.is_kept and rec.decision.override is True
    assert rec.decision.issues=={"BLUR","DUPLICATE"}
    assert rec.decision.group_id=="group-a"
    assert rec.decision.machine_rank==2
    assert rec.phash==b"\x12"*32
    assert rec.face_regions==[(0.1,0.2,0.3,0.4)]
    assert rec.thumbnail_png==b""
    store.close()


def test_relink_restores_existing_relative_files_without_overwriting(tmp_path):
    root=tmp_path/"source";root.mkdir()
    rec=_record(root)
    catalog=SessionCatalog(tmp_path/"app"/"history.db")
    run=catalog.record_run(root,None,source_mode="JPG_PLUS_RAW",records=[rec])
    target=tmp_path/"moved-source"
    root.rename(target)
    assert not root.exists()
    with pytest.raises(ValueError,match="RELINK"):
        catalog.relink(run.run_id,jpg_root=tmp_path/"missing")
    relinked=catalog.relink(run.run_id,jpg_root=target)
    assert relinked.source_root==target.resolve()
    assert catalog.load_run(run.run_id)[0].asset.path==target/"portrait.jpg"
    assert (target/"portrait.jpg").read_bytes()
    catalog.close()


def test_relink_rejects_changed_companion_with_same_size_and_mtime(tmp_path):
    import os
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    jpg_root = tmp_path / "source"
    jpg_root.mkdir()
    raw_root = tmp_path / "raw"
    raw_root.mkdir()
    rec = _record(jpg_root)
    companion = raw_root / "portrait.cr3"
    companion.write_bytes(b"original")
    rec.asset.companions = (companion,)
    rec.source_fingerprints = capture_source_fingerprints([rec.asset.path, companion])
    catalog = SessionCatalog(tmp_path / "app" / "history.db")
    try:
        run = catalog.record_run(jpg_root, raw_root, source_mode="JPG_PLUS_RAW", records=[rec])
        target = tmp_path / "new-raw"
        raw_root.rename(target)
        moved = target / companion.name
        before = moved.stat()
        moved.write_bytes(b"replaced")
        os.utime(moved, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert moved.stat().st_size == before.st_size
        assert moved.stat().st_mtime_ns == before.st_mtime_ns

        with pytest.raises(ValueError, match="RELINK_FINGERPRINT_CONFLICT"):
            catalog.relink(run.run_id, raw_root=target)
        assert catalog.list_runs()[0].raw_root == raw_root
        assert moved.read_bytes() == b"replaced"

        moved.write_bytes(b"original")
        os.utime(moved, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert catalog.relink(run.run_id, raw_root=target).raw_root == target
    finally:
        catalog.close()


def test_legacy_history_counts_unreadable_photo_once_after_reopen(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    record = _record(root)
    record.status = "UNREADABLE"
    db = tmp_path / "app" / "history.db"
    catalog = SessionCatalog(db)
    catalog.record_run(root, None, source_mode="JPG_PLUS_RAW", records=[record])
    # An older catalog stored only the classified OK rows in review totals.
    catalog.connection.execute("UPDATE session_catalog SET kept=0,rejected=0")
    catalog.connection.execute("DROP TABLE IF EXISTS ui_migrations")
    catalog.close()

    for _ in range(2):
        catalog = SessionCatalog(db)
        entry = catalog.list_runs()[0]
        assert (entry.total, entry.kept, entry.rejected) == (1, 0, 1)
        catalog.close()
