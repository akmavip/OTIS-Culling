"""Independent Windows review regressions. Every file belongs to tmp_path."""
from dataclasses import replace
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.transfers.journal import TransferJournal, read_events
from otis_culling.transfers.move_transaction import MoveService
from otis_culling.transfers.multi_root_copy import prepare_dual_root_copy, VerifiedMultiRootCopyService
from test_move_recovery_fault_matrix import _setup


def test_empty_second_root_is_part_of_family_preview(tmp_path):
    jpg, raw, dest = (tmp_path / name for name in ("jpg", "raw", "dest"))
    (jpg / "session").mkdir(parents=True)
    raw.mkdir()
    primary = jpg / "session" / "A.jpg"
    primary.write_bytes(b"original")
    asset = PhotoAsset("a", primary, jpg, "session/A.jpg")
    plan = prepare_dual_root_copy(jpg, raw, dest, [PhotoAnalysis(asset, PhotoDecision("a"))])
    (raw / "session").mkdir()
    (raw / "session" / "a.cr3").write_bytes(b"new companion")
    result = VerifiedMultiRootCopyService(tmp_path / "journal").commit(plan)
    assert result.status == "ABORTED"
    assert not dest.exists()


def test_move_rechecks_family_just_before_source_removal(tmp_path):
    src, _, plan, service, before = _setup(tmp_path)
    def add_member(stage, member):
        if stage == "BEFORE_SOURCE_REMOVAL":
            (src / "DC1.nef").write_bytes(b"late member")
    service.fault_hook = add_member
    assert service.commit(plan, confirmation_id=plan.tx_id).status != "MOVE_COMMITTED"
    assert all((src / relative).is_file() for relative in before)
    assert "SOURCE_REMOVE_INTENT" not in [e["stage"] for e in read_events(service.journal_root, plan.tx_id)]


@pytest.mark.parametrize("terminal", ["MOVE_COMMITTED", "COMMITTED", "RESTORED"])
def test_terminal_jsonl_wins_after_index_failure(tmp_path, monkeypatch, terminal):
    from otis_culling.transfers.copy_transaction import VerifiedCopyService
    src, dest, plan, service, _ = _setup(tmp_path)
    key = plan.tx_id
    if terminal == "RESTORED":
        assert service.commit(plan, confirmation_id=key).status == "MOVE_COMMITTED"
    update = TransferJournal._index
    def fail_index(self, event):
        if event["stage"] == terminal:
            raise sqlite3.OperationalError("secondary index unavailable")
        return update(self, event)
    monkeypatch.setattr(TransferJournal, "_index", fail_index)
    if terminal == "COMMITTED":
        result = VerifiedCopyService(service.journal_root).commit(replace(plan, mode="COPY"))
    elif terminal == "RESTORED":
        result = service.rollback(plan, confirmation_id=key)
        key += "-rollback"
    else:
        result = service.commit(plan, confirmation_id=key)
    assert result.status == terminal, result.diagnostic
    assert read_events(service.journal_root, key)[-1]["stage"] == terminal


def test_pending_rollback_requires_new_confirmation_and_preview(tmp_path):
    _, dest, plan, service, _ = _setup(tmp_path)
    assert service.commit(plan, confirmation_id=plan.tx_id).status == "MOVE_COMMITTED"
    class Crash(BaseException):
        pass
    def stop(stage, member):
        if stage == "DESTINATION_REMOVED":
            raise Crash()
    service.fault_hook = stop
    with pytest.raises(Crash):
        service.rollback(plan, confirmation_id=plan.tx_id)
    fresh = MoveService(service.journal_root, service.vault_root)
    before = {p.name: p.read_bytes() for p in dest.iterdir()}
    assert len(before) == 2
    assert fresh.recover_unfinished()[plan.tx_id].status == "ROLLBACK_PENDING"
    assert fresh.recover_one(plan.tx_id, confirmation_id=plan.tx_id).status != "RESTORED"
    assert fresh.recover(plan).status != "RESTORED"
    assert {p.name: p.read_bytes() for p in dest.iterdir()} == before
    assert fresh.recover_one(plan.tx_id, confirmation_id=plan.tx_id, expected_plan=plan).status == "RESTORED"


def test_missing_source_without_durable_removal_intent_is_preserved(tmp_path):
    src, dest, plan, service, before = _setup(tmp_path)
    def stop(stage, member):
        if stage == "RECOVERY_VAULT_VERIFIED":
            raise OSError("stop before cleanup")
    service.fault_hook = stop
    assert service.commit(plan, confirmation_id=plan.tx_id).status == "PARTIAL"
    first = plan.members[0]
    relocated = src / "relocated"
    first.source_path.rename(relocated)
    outcome = service.recover_one(plan.tx_id, confirmation_id=plan.tx_id, expected_plan=plan)
    assert outcome.status == "CONFLICT_NEEDS_USER"
    assert not first.source_path.exists()
    assert relocated.read_bytes() == first.destination_path.read_bytes()


def test_legacy_copy_pending_visible_without_duplicate_child_inventory(tmp_path):
    service = MoveService(tmp_path / "journal", tmp_path / "vault")
    TransferJournal(service.journal_root, "old-parent").append("PREPARED", extra={"children": ["old-child"]})
    TransferJournal(service.journal_root, "old-child").append("PREPARED")
    TransferJournal(service.journal_root, "old-single").append("PREPARED")
    TransferJournal(service.journal_root, "done").append("COMMITTED")
    assert service.inventory() == {
        "old-parent": (None, "LEGACY_REVIEW_REQUIRED"),
        "old-single": (None, "LEGACY_REVIEW_REQUIRED"),
    }


def test_real_temp_written_exit_cleans_only_the_owned_temp(tmp_path):
    src, dest = tmp_path / "src", tmp_path / "dest"
    src.mkdir()
    dest.mkdir()
    source = src / "a.jpg"
    source.write_bytes(b"x" * 65536)
    foreign = dest / (".otis-culling-tx-" + "a" * 32 + ".tmp")
    foreign.write_bytes(source.read_bytes())
    foreign_id = foreign.stat().st_ino
    program = """
from pathlib import Path
import os, sys
from otis_culling.transfers.plan import prepare_copy_plan
from otis_culling.transfers.copy_transaction import VerifiedCopyService
root = Path(sys.argv[1])
plan = prepare_copy_plan(root / "src", root / "dest", ["a.jpg"])
def kill(stage, member):
    if stage == "TEMP_WRITTEN":
        os._exit(37)
VerifiedCopyService(root / "journal", fault_hook=kill).commit(plan)
"""
    child = subprocess.run([sys.executable, "-c", program, str(tmp_path)], timeout=30)
    assert child.returncode == 37
    service = MoveService(tmp_path / "journal", tmp_path / "vault")
    ((key, (plan, state)),) = service.inventory().items()
    assert state == "COPY_INTERRUPTED"
    assert service.recover_one(key, confirmation_id=key, expected_plan=plan).status == "COMMITTED"
    assert set(dest.iterdir()) == {foreign, dest / "a.jpg"}
    assert foreign.stat().st_ino == foreign_id
    assert foreign.read_bytes() == (dest / "a.jpg").read_bytes() == source.read_bytes()


def test_historical_partial_after_flushed_commit_cannot_schedule_forward_recovery(tmp_path):
    src, dest, plan, service, before = _setup(tmp_path)
    assert service.commit(plan, confirmation_id=plan.tx_id).status == "MOVE_COMMITTED"
    log = TransferJournal(service.journal_root, plan.tx_id)
    log.append("PARTIAL", extra={"error": "OperationalError"})
    # Released writers could append PARTIAL when indexing the flushed terminal record failed.
    assert service.inventory()[plan.tx_id][1] == "MOVE_COMMITTED"
    assert service.recover_unfinished() == {}
    assert service.recover_one(plan.tx_id, confirmation_id=plan.tx_id, expected_plan=plan).status == "CONFLICT_NEEDS_USER"
    assert all(not (src / name).exists() and (dest / name).exists() for name in before)
    TransferJournal(service.journal_root, plan.tx_id)
    with sqlite3.connect(service.journal_root / "transactions.sqlite3") as db:
        assert db.execute("SELECT stage FROM transactions WHERE tx_id=?", (plan.tx_id,)).fetchone() == ("MOVE_COMMITTED",)
