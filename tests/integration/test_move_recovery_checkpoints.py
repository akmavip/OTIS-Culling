"""CM16: recovery inventory never assumes source may be deleted."""
from otis_culling.transfers.plan import prepare_copy_plan
from otis_culling.transfers.copy_transaction import VerifiedCopyService
from otis_culling.transfers.recovery import inspect_interrupted_transfer


def test_copy_partial_after_publish_detects_both_verified_copies(tmp_path):
    root=tmp_path/"source"
    root.mkdir()
    (root/"a.jpg").write_bytes(b"original")
    destination=tmp_path/"dest"
    plan=prepare_copy_plan(root,destination,["a.jpg"])
    def inject(stage,member):
        if stage=="PUBLISHED":
            raise RuntimeError("simulated power failure")
    result=VerifiedCopyService(tmp_path/"journals",fault_hook=inject).commit(plan)
    assert result.status=="PARTIAL"
    report=inspect_interrupted_transfer(plan,tmp_path/"journals")
    assert report.status=="NEEDS_MANUAL_RECOVERY"
    assert report.safe_to_delete_original is False
    assert report.verified_destination_members==("a.jpg",)
    assert (root/"a.jpg").read_bytes()==b"original"


def test_move_stays_disabled_even_after_verified_copy(tmp_path):
    from otis_culling.transfers.move_transaction import commit_physical_move
    root=tmp_path/"source"
    root.mkdir()
    (root/"a.jpg").write_bytes(b"unreplaceable original")
    plan=prepare_copy_plan(root,tmp_path/"dest",["a.jpg"])
    result=commit_physical_move(plan)
    assert result.status=="MOVE_DISABLED"
    assert (root/"a.jpg").read_bytes()==b"unreplaceable original"
    assert not (tmp_path/"dest"/"a.jpg").exists()
