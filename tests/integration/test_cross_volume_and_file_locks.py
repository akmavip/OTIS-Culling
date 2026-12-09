"""CM16 fail closed: interrupted transfers never auto-replace altered target."""
from otis_culling.transfers.plan import prepare_copy_plan
from otis_culling.transfers.recovery import inspect_interrupted_transfer


def test_conflicting_dest_requires_manual_review(tmp_path):
    root=tmp_path/"source"
    root.mkdir()
    (root/"a.jpg").write_bytes(b"source-original")
    plan=prepare_copy_plan(root,tmp_path/"dest",["a.jpg"])
    (tmp_path/"dest").mkdir()
    (tmp_path/"dest"/"a.jpg").write_bytes(b"someone-else-photo")
    result=inspect_interrupted_transfer(plan,tmp_path/"journal")
    assert result.status=="CONFLICT_NEEDS_USER"
    assert not result.safe_to_delete_original
    assert (root/"a.jpg").read_bytes()==b"source-original"
    assert (tmp_path/"dest"/"a.jpg").read_bytes()==b"someone-else-photo"
