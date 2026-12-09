"""CM16-02 exceptional paths stay non-destructive, including failed vault."""
from hashlib import sha256
from pathlib import Path

from otis_culling.transfers.move_transaction import MoveService
from test_move_recovery_fault_matrix import _setup


def test_crashed_move_restores_from_verified_destination_if_vault_damaged(tmp_path):
    source,destination,plan,service,before=_setup(tmp_path)
    def crash(stage,member):
        if stage=="SOURCE_REMOVED":
            raise RuntimeError("fault after deletion")
    failing=MoveService(tmp_path/"journal",tmp_path/"vault",
                        experimental_enabled=True,fault_hook=crash)
    assert failing.commit(plan,confirmation_id=plan.tx_id).status=="PARTIAL"
    missing=[name for name in before if not (source/name).exists()]
    assert missing
    # Recovery vault unreadable but destination copy remains hash-verified.
    archived=tmp_path/"vault"/plan.tx_id/missing[0]
    archived.write_bytes(b"CORRUPTED_VAULT")
    fresh=MoveService(tmp_path/"journal",tmp_path/"vault")
    result = fresh.recover_one(plan.tx_id, confirmation_id=plan.tx_id, expected_plan=plan)
    assert result.status == "RECOVERED"
    for name,digest in before.items():
        assert sha256((source/name).read_bytes()).hexdigest()==digest


def test_rollback_can_be_retried_idempotently_without_deleting_sources(tmp_path):
    source,destination,plan,service,before=_setup(tmp_path)
    assert service.commit(plan,confirmation_id=plan.tx_id).status=="MOVE_COMMITTED"
    assert service.rollback(plan,confirmation_id=plan.tx_id).status=="RESTORED"
    assert service.rollback(plan,confirmation_id=plan.tx_id).status=="RESTORED"
    assert not any(destination.rglob("*.jpg"))
    assert all(sha256((source/name).read_bytes()).hexdigest()==digest
               for name,digest in before.items())


def test_source_file_lock_failure_keeps_entire_family_recoverable(tmp_path):
    source,destination,plan,service,before=_setup(tmp_path)
    # A real Windows reader shares reads/writes but refuses deletion of its open file.
    with (source/"DC1.jpg").open("rb") as reader:
        outcome=service.commit(plan,confirmation_id=plan.tx_id)
        assert outcome.status=="PARTIAL", outcome.diagnostic
        assert reader.read()
        assert all((source/name).is_file() for name in before)
    fresh = MoveService(tmp_path/"journal", tmp_path/"vault")
    result = fresh.recover_one(plan.tx_id, confirmation_id=plan.tx_id, expected_plan=plan)
    assert result.status == "SOURCE_INTACT"
    assert all(sha256((source/name).read_bytes()).hexdigest()==digest
               for name,digest in before.items())
