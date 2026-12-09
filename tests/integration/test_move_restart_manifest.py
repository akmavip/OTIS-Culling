"""CM16-02: restart-safe journal and recovery from persisted plan evidence."""
from hashlib import sha256
import json

from otis_culling.transfers.journal import TransferJournal
from otis_culling.transfers.move_transaction import MoveService
from test_move_recovery_fault_matrix import _setup


def test_journal_sequence_continues_after_process_restart(tmp_path):
    root=tmp_path/"journals"
    TransferJournal(root,"test-id").append("MOVE_PREPARED")
    TransferJournal(root,"test-id").append("RECOVERY_VAULT_VERIFIED")
    rows=[json.loads(x) for x in (root/"test-id.jsonl").read_text(encoding="utf8").splitlines()]
    assert [x["seq"] for x in rows]==[1,2]


def test_recovery_from_stored_manifest_after_simulated_restart(tmp_path):
    source,dest,plan,service,originals=_setup(tmp_path)

    def crash(stage,member):
        if stage=="SOURCE_REMOVED":
            raise RuntimeError("CRASH_AFTER_PHYSICAL_UNLINK")

    crashing=MoveService(tmp_path/"journal",tmp_path/"vault",
                         experimental_enabled=True,fault_hook=crash)
    partial=crashing.commit(plan,confirmation_id=plan.tx_id)
    assert partial.status=="PARTIAL"
    assert (tmp_path/"journal"/(plan.tx_id+".plan.json")).is_file()

    # Reconstruct a completely fresh service without in-memory TransferPlan.
    reconnected=MoveService(tmp_path/"journal",tmp_path/"vault")
    saved, state = reconnected.inventory()[plan.tx_id]
    assert state == "INTERRUPTED"
    outcome = reconnected.recover_one(saved.tx_id, confirmation_id=saved.tx_id, expected_plan=saved)
    assert outcome.status == "RECOVERED"
    assert reconnected.recover_unfinished()=={}
    assert all(sha256((source/name).read_bytes()).hexdigest()==expected
               for name,expected in originals.items())


def test_committed_move_is_not_automatically_undone_on_next_start(tmp_path):
    source,dest,plan,service,originals=_setup(tmp_path)
    result=service.commit(plan,confirmation_id=plan.tx_id)
    assert result.status=="MOVE_COMMITTED"
    assert MoveService(tmp_path/"journal",tmp_path/"vault").recover_unfinished()=={}
    assert all(not (source/name).exists() for name in originals)
    assert all((dest/name).exists() for name in originals)


def test_corrupt_recovery_manifest_is_reported_and_never_executed(tmp_path):
    root=tmp_path/"journal"
    root.mkdir()
    key="untrusted-plan"
    (root/(key+".plan.json")).write_text(
        '{"source_root":"C:/Windows","members":[{"relative_path":"../../secret"}]}',
        encoding="utf8"
    )
    result=MoveService(root,tmp_path/"vault").recover_unfinished()
    assert result[key].status=="CONFLICT_NEEDS_USER"
    assert not (tmp_path/"vault").exists()
