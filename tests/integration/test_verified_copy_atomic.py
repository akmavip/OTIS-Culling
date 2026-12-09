"""CM15: copy verifies SHA256 with crash/retry fail-safe semantics."""
from hashlib import sha256
import pytest

from otis_culling.transfers.plan import prepare_copy_plan
from otis_culling.transfers.copy_transaction import VerifiedCopyService


def _fixture(tmp_path):
    root=tmp_path/"src"
    root.mkdir()
    original={}
    for ext in ("JPG","CR3","XMP"):
        path=root/("wedding."+ext)
        path.write_bytes(bytes(range(256))*10)
        original[path.name]=sha256(path.read_bytes()).hexdigest()
    return root,original


def test_verified_copy_keeps_originals_byte_identical(tmp_path):
    root,original=_fixture(tmp_path)
    dest=tmp_path/"dest"
    plan=prepare_copy_plan(root,dest,list(original))
    outcome=VerifiedCopyService(tmp_path/"journal").commit(plan)
    assert outcome.status=="COMMITTED"
    assert len(outcome.copied)==3
    for name,digest in original.items():
        assert sha256((root/name).read_bytes()).hexdigest()==digest
        assert sha256((dest/name).read_bytes()).hexdigest()==digest


def test_source_changed_after_plan_blocks_before_any_write(tmp_path):
    root,_=_fixture(tmp_path)
    dest=tmp_path/"dest"
    plan=prepare_copy_plan(root,dest,["wedding.JPG"])
    (root/"wedding.JPG").write_bytes(b"changed")
    outcome=VerifiedCopyService(tmp_path/"journal").commit(plan)
    assert outcome.status=="ABORTED"
    assert not (dest/"wedding.JPG").exists()
    assert (root/"wedding.JPG").read_bytes()==b"changed"


def test_copy_interruption_does_not_delete_original(tmp_path):
    root,original=_fixture(tmp_path)
    dest=tmp_path/"dest"
    plan=prepare_copy_plan(root,dest,["wedding.JPG","wedding.CR3"])
    def stop(point,member):
        if point=="TEMP_VERIFIED":
            raise RuntimeError("SIMULATED_CRASH")
    outcome=VerifiedCopyService(tmp_path/"journal",fault_hook=stop).commit(plan)
    assert outcome.status in ("PARTIAL","ABORTED")
    for name,digest in original.items():
        assert sha256((root/name).read_bytes()).hexdigest()==digest


def test_v6_legacy_move_setting_creates_copy_plan_without_source_mutation(tmp_path):
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.desktop.transfer_dialog import prepare_transfer_plan_for_new_job
    from otis_culling.domain.settings import validate_settings
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.sources.fingerprints import capture_source_fingerprints
    from otis_culling.transfers.journal import TransferJournal, read_events

    root, original = _fixture(tmp_path)
    paths = tuple(root / name for name in original)
    asset = PhotoAsset("wedding", paths[0], root, paths[0].name, companions=paths[1:])
    row = PhotoAnalysis(asset, PhotoDecision(asset.asset_id, override=True))
    row.source_fingerprints = capture_source_fingerprints(paths)
    settings = validate_settings({"transfer_mode": "MOVE"})
    journals = tmp_path / "journal"
    old_move = TransferJournal(journals, "legacy-move")
    old_move.append("MOVE_PREPARED", extra={"count": 1})
    old_journal = old_move.path.read_bytes()

    destination = tmp_path / "dest"
    plan = prepare_transfer_plan_for_new_job(
        root, None, destination, [row], stored_mode=settings.transfer_mode,
        expected_keep=True, run_id="saved-run")
    assert plan.mode == "COPY" and plan.run_id == "saved-run"
    outcome = VerifiedCopyService(journals).commit(plan)
    assert outcome.status == "COMMITTED" and len(outcome.copied) == len(original)
    for name, wanted in original.items():
        assert sha256((root / name).read_bytes()).hexdigest() == wanted
        assert sha256((destination / name).read_bytes()).hexdigest() == wanted
    assert settings.transfer_mode == "MOVE"
    assert old_move.path.read_bytes() == old_journal
    assert read_events(journals, "legacy-move")[-1]["stage"] == "MOVE_PREPARED"
