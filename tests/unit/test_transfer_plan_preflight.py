"""CM15: no transfers when invalid; source remains immutable."""
from pathlib import Path
import pytest

from otis_culling.transfers.plan import prepare_copy_plan
from otis_culling.transfers.preflight import TransferPreflightError


def _sources(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    for name in ("DC1.JPG","DC1.CR3","DC1.XMP"):
        (root/name).write_bytes(name.encode())
    return root


def test_family_plan_includes_every_physical_member_without_writes(tmp_path):
    root = _sources(tmp_path)
    destination = tmp_path / "output"
    plan=prepare_copy_plan(root,destination,["DC1.JPG","DC1.CR3","DC1.XMP"])
    assert len(plan.members)==3
    assert {x.relative_path for x in plan.members}=={"DC1.JPG","DC1.CR3","DC1.XMP"}
    assert not destination.exists()
    assert {p.name for p in root.iterdir()}=={"DC1.JPG","DC1.CR3","DC1.XMP"}


@pytest.mark.parametrize("destination",["source","source/nested"])
def test_cannot_transfer_into_source_or_itself(tmp_path,destination):
    root=_sources(tmp_path)
    with pytest.raises(TransferPreflightError):
        prepare_copy_plan(root,tmp_path/destination,["DC1.JPG"])


def test_existing_destination_and_missing_member_block_entire_plan(tmp_path):
    root=_sources(tmp_path)
    dest=tmp_path/"output"
    dest.mkdir()
    (dest/"DC1.JPG").write_bytes(b"existing")
    with pytest.raises(TransferPreflightError,match="DESTINATION_EXISTS"):
        prepare_copy_plan(root,dest,["DC1.JPG"])
    assert (dest/"DC1.JPG").read_bytes()==b"existing"
    with pytest.raises(TransferPreflightError,match="SOURCE_MISSING"):
        prepare_copy_plan(root,dest,["DC1.MISSING"])
