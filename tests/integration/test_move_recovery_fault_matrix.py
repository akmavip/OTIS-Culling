"""CM16 reversible physical MOVE protocol, synthetic copies ONLY.

MOVE must remain disabled in UI until an independent safety audit and full
fault-injection matrix pass. These tests never access customer photo folders.
"""
from dataclasses import replace
from hashlib import sha256

from otis_culling.transfers.plan import prepare_copy_plan
from otis_culling.transfers.move_transaction import MoveService


def _setup(tmp_path):
    source=tmp_path/"source"
    source.mkdir()
    before={}
    for name in ("DC1.jpg","DC1.cr3","DC1.xmp"):
        member=source/name
        member.write_bytes((name.encode()+b"synthetic copyrighted by tester")*10)
        before[name]=sha256(member.read_bytes()).hexdigest()
    destination=tmp_path/"output"
    copy_plan=prepare_copy_plan(source,destination,["DC1.jpg"])
    plan=replace(copy_plan,mode="MOVE")
    service=MoveService(tmp_path/"journal",tmp_path/"vault",
                        experimental_enabled=True)
    return source,destination,plan,service,before


def test_opt_in_move_commit_and_rollback_restores_all_companions(tmp_path):
    source,destination,plan,service,before=_setup(tmp_path)
    committed=service.commit(plan,confirmation_id=plan.tx_id)
    assert committed.status=="MOVE_COMMITTED",committed.diagnostic
    for name,expected in before.items():
        assert not (source/name).exists()
        assert sha256((destination/name).read_bytes()).hexdigest()==expected
        assert sha256((tmp_path/"vault"/plan.tx_id/name).read_bytes()).hexdigest()==expected
    result=service.rollback(plan,confirmation_id=plan.tx_id)
    assert result.status=="RESTORED",result.diagnostic
    for name,expected in before.items():
        assert sha256((source/name).read_bytes()).hexdigest()==expected
        assert not (destination/name).exists()


def test_unconfirmed_move_is_noop(tmp_path):
    source,destination,plan,service,before=_setup(tmp_path)
    blocked=service.commit(plan,confirmation_id="wrong")
    assert blocked.status=="MOVE_DISABLED"
    assert not destination.exists()
    assert {p.name:sha256(p.read_bytes()).hexdigest() for p in source.iterdir()}==before


def test_default_service_disables_move_even_with_confirmation(tmp_path):
    source,destination,plan,service,before=_setup(tmp_path)
    ordinary=MoveService(tmp_path/"j",tmp_path/"vault")
    assert ordinary.commit(plan,confirmation_id=plan.tx_id).status=="MOVE_DISABLED"
    assert all((source/name).exists() for name in before)
    assert not destination.exists()


def test_fault_after_source_unlink_is_recovered_without_data_loss(tmp_path):
    source,destination,plan,service,before=_setup(tmp_path)
    def failure(stage,member):
        if stage=="SOURCE_REMOVED":
            raise RuntimeError("TEST_CRASH_AFTER_SOURCE_DELETE")
    crashing=MoveService(tmp_path/"journal",tmp_path/"vault",
                         experimental_enabled=True,fault_hook=failure)
    outcome=crashing.commit(plan,confirmation_id=plan.tx_id)
    assert outcome.status=="PARTIAL"
    assert any(not (source/name).exists() for name in before)
    restored=service.recover(plan, confirmation_id=plan.tx_id)
    assert restored.status=="RECOVERED",restored.diagnostic
    for name,expected in before.items():
        assert sha256((source/name).read_bytes()).hexdigest()==expected


def test_modified_destination_refuses_rollback_with_no_overwrite(tmp_path):
    source,destination,plan,service,before=_setup(tmp_path)
    assert service.commit(plan,confirmation_id=plan.tx_id).status=="MOVE_COMMITTED"
    (destination/"DC1.cr3").write_bytes(b"user edited destination")
    result=service.rollback(plan,confirmation_id=plan.tx_id)
    assert result.status=="CONFLICT_NEEDS_USER"
    assert (destination/"DC1.cr3").read_bytes()==b"user edited destination"
    assert not (source/"DC1.cr3").exists()
    assert sha256((tmp_path/"vault"/plan.tx_id/"DC1.cr3").read_bytes()).hexdigest()==before["DC1.cr3"]
