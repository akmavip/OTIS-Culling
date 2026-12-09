"""Independent review reproductions; every original is created in tmp_path."""
from dataclasses import replace
import os
import sqlite3

import pytest

from otis_culling.transfers.copy_transaction import VerifiedCopyService
from otis_culling.transfers.move_transaction import MoveService
from otis_culling.transfers.journal import TransferJournal, read_events
from test_move_recovery_fault_matrix import _setup


def stop_first_publication(stage, member):
    if stage == "PUBLISHED":
        raise OSError("test interruption after publication")


def interrupted_move(tmp_path):
    source, destination, plan, service, hashes = _setup(tmp_path)
    def stop(stage, member):
        if stage == "SOURCE_REMOVED":
            raise OSError("test interruption after cleanup")
    active = MoveService(service.journal_root, service.vault_root,
                         experimental_enabled=True, fault_hook=stop)
    assert active.commit(plan, confirmation_id=plan.tx_id).status == "PARTIAL"
    return source, destination, plan, service, hashes


def test_single_copy_resume_from_disk_verifies_existing_owned_member(tmp_path):
    source, dest, plan, service, before = _setup(tmp_path)
    plan = replace(plan, mode="COPY")
    journal = service.journal_root
    stopped = VerifiedCopyService(journal, fault_hook=stop_first_publication).commit(plan)
    assert stopped.status == "PARTIAL"
    existing = dest / stopped.copied[0]
    identity = existing.stat().st_ino
    saved, state = service.inventory()[plan.tx_id]
    assert state == "COPY_INTERRUPTED" and saved == plan
    outcome = VerifiedCopyService(journal).commit(saved)
    assert outcome.status == "COMMITTED", outcome.diagnostic
    assert set(outcome.copied) == set(before)
    assert existing.stat().st_ino == identity
    assert all((source/n).read_bytes() == (dest/n).read_bytes() for n in before)
    assert plan.tx_id not in service.inventory()


@pytest.mark.parametrize("kind", ["equal-unowned", "edited-owned", "replaced-owned"])
def test_resume_preserves_foreign_or_altered_target(tmp_path, kind):
    source, dest, plan, service, before = _setup(tmp_path)
    plan = replace(plan, mode="COPY")
    stopped = VerifiedCopyService(service.journal_root, fault_hook=stop_first_publication).commit(plan)
    owned = dest / stopped.copied[0]
    if kind == "equal-unowned":
        foreign = next(m for m in plan.members if m.destination_path != owned)
        foreign.destination_path.write_bytes(foreign.source_path.read_bytes())
    elif kind == "edited-owned":
        owned.write_bytes(b"user edit")
    else:
        fresh = tmp_path / "independent"
        fresh.write_bytes(owned.read_bytes())
        os.replace(fresh, owned)
    snapshot = {p.name: (p.stat().st_ino, p.read_bytes()) for p in dest.iterdir()}
    outcome = VerifiedCopyService(service.journal_root).commit(plan)
    assert outcome.status == "CONFLICT_NEEDS_USER"
    assert {p.name: (p.stat().st_ino, p.read_bytes()) for p in dest.iterdir()} == snapshot


def test_torn_tail_restores_only_from_verified_vault_and_preserves_evidence(tmp_path):
    src, dest, plan, service, before = interrupted_move(tmp_path)
    path = service.journal_root / (plan.tx_id + ".jsonl")
    with path.open("ab") as stream:
        stream.write(b'{"seq":')
    raw = path.read_bytes()
    assert service.inventory()[plan.tx_id][1] == "DEGRADED_RESTORE_ONLY"
    result = service.recover_one(plan.tx_id, confirmation_id=plan.tx_id, expected_plan=plan)
    assert result.status == "RECOVERED_DEGRADED", result.diagnostic
    assert path.read_bytes() == raw
    assert all((src/n).read_bytes() == (dest/n).read_bytes() for n in before)
    assert service.rollback(plan, confirmation_id=plan.tx_id).status == "CONFLICT_NEEDS_USER"
    assert service.recover_unfinished() == {}


@pytest.mark.parametrize("corruption", ["interior", "terminated", "unverified-vault"])
def test_degraded_recovery_rejects_interior_damage_or_bad_vault(tmp_path, corruption):
    src, dest, plan, service, before = interrupted_move(tmp_path)
    path = service.journal_root / (plan.tx_id + ".jsonl")
    previous = path.read_bytes()
    if corruption == "interior":
        path.write_bytes(b'{bad}\n' + previous + b'{"seq":')
    elif corruption == "terminated":
        path.write_bytes(previous + b'{bad}\n')
    else:
        path.write_bytes(previous + b'{"seq":')
        (service.vault_root/plan.tx_id/plan.members[0].relative_path).write_bytes(b"wrong")
    missing = {n for n in before if not (src/n).exists()}
    assert service.recover_one(plan.tx_id, confirmation_id=plan.tx_id, expected_plan=plan).status == "CONFLICT_NEEDS_USER"
    assert {n for n in before if not (src/n).exists()} == missing
    assert all((dest/n).is_file() for n in before)


def test_corrupted_index_quarantined_and_rebuilt_from_durable_journals(tmp_path):
    src, dest, plan, service, before = interrupted_move(tmp_path)
    TransferJournal(service.journal_root, "unrelated").append("COMMITTED")
    index = service.journal_root / "transactions.sqlite3"
    broken = b"synthetic corrupt derived index"
    index.write_bytes(broken)
    result = service.recover_one(plan.tx_id, confirmation_id=plan.tx_id, expected_plan=plan)
    assert result.status == "RECOVERED", result.diagnostic
    quarantined = list(service.journal_root.glob("transactions.sqlite3.corrupt-*"))
    assert any(p.read_bytes() == broken for p in quarantined)
    with sqlite3.connect(index) as database:
        rows = dict(database.execute("SELECT tx_id, stage FROM transactions"))
    assert rows["unrelated"] == "COMMITTED"
    assert rows[plan.tx_id] == "ORIGINALS_RECOVERED"
    assert all((src/n).read_bytes() == (dest/n).read_bytes() for n in before)


def test_explicit_copy_resume_requires_matching_confirmation_and_preview(tmp_path):
    _, dest, plan, service, _ = _setup(tmp_path)
    plan = replace(plan, mode="COPY")
    VerifiedCopyService(service.journal_root, fault_hook=stop_first_publication).commit(plan)
    original = set(dest.iterdir())
    assert service.recover_unfinished()[plan.tx_id].status == "COPY_INTERRUPTED"
    assert service.recover_one(plan.tx_id, confirmation_id="other").status != "COMMITTED"
    assert service.recover_one(plan.tx_id, confirmation_id=plan.tx_id,
                               expected_plan=replace(plan, run_id="other")).status == "CONFLICT_NEEDS_USER"
    assert set(dest.iterdir()) == original
    outcome = service.recover_one(plan.tx_id, confirmation_id=plan.tx_id, expected_plan=plan)
    assert outcome.status == "COMMITTED", outcome.diagnostic


@pytest.mark.parametrize("alter_first", [False, True])
def test_dual_root_resumes_as_one_preview_after_first_child_commit(tmp_path, monkeypatch, alter_first):
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.transfers.multi_root_copy import prepare_dual_root_copy, VerifiedMultiRootCopyService

    jpg, raw, dest = (tmp_path / name for name in ("jpg", "raw", "dest"))
    jpg.mkdir()
    raw.mkdir()
    primary, companion = jpg / "a.jpg", raw / "a.cr3"
    primary.write_bytes(b"jpg")
    companion.write_bytes(b"raw")
    asset = PhotoAsset("a", primary, jpg, primary.name, companions=(companion,))
    plan = prepare_dual_root_copy(jpg, raw, dest, [PhotoAnalysis(asset, PhotoDecision("a"))])
    journal = tmp_path / "journal"
    service = MoveService(journal, tmp_path / "vault")
    append = TransferJournal.append

    def interrupt(self, stage, **kwargs):
        if stage == "PREPARED" and self.tx_id == plan.plans[1].tx_id:
            raise OSError("synthetic interruption before RAW")
        return append(self, stage, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(TransferJournal, "append", interrupt)
        outcome = VerifiedMultiRootCopyService(journal).commit(plan)
    assert outcome.status == "PARTIAL", outcome.diagnostic
    assert service.inventory() == {plan.tx_id: (plan, "COPY_INTERRUPTED")}
    existing = dest / "JPG" / primary.name
    identity = existing.stat().st_ino
    if alter_first:
        existing.write_bytes(b"edited")
    result = service.recover_one(plan.tx_id, confirmation_id=plan.tx_id, expected_plan=plan)
    if alter_first:
        assert result.status == "CONFLICT_NEEDS_USER"
        assert existing.read_bytes() == b"edited"
        assert not (dest / "RAW" / companion.name).exists()
    else:
        assert result.status == "COMMITTED", result.diagnostic
        assert (dest / "RAW" / companion.name).read_bytes() == b"raw"
        assert existing.stat().st_ino == identity
        assert existing.read_bytes() == b"jpg"
        assert service.inventory() == {}
    assert (primary.read_bytes(), companion.read_bytes()) == (b"jpg", b"raw")


@pytest.mark.parametrize("damage", ["empty", "missing-table"])
def test_empty_index_rebuilds_from_all_journals(tmp_path, damage):
    journal = tmp_path / "journal"
    TransferJournal(journal, "first").append("COMMITTED")
    TransferJournal(journal, "second").append("PREPARED")
    index = journal / "transactions.sqlite3"
    if damage == "empty":
        index.write_bytes(b"")
    else:
        from contextlib import closing
        with closing(sqlite3.connect(index)) as db, db:
            db.execute("DROP TABLE transactions")
    TransferJournal(journal, "second").append("COMMITTED")
    with sqlite3.connect(index) as db:
        assert dict(db.execute("SELECT tx_id, stage FROM transactions")) == {
            "first": "COMMITTED", "second": "COMMITTED"
        }


@pytest.mark.parametrize("stage,expected", [
    ("PUBLISHED", "COMMITTED"),
    ("BEFORE_PUBLICATION_RECORD", "CONFLICT_NEEDS_USER"),
])
def test_real_copy_process_exit_respects_durable_publication(tmp_path, stage, expected):
    import subprocess
    import sys

    src = tmp_path / "source"
    src.mkdir()
    (src / "a.jpg").write_bytes(b"original jpeg")
    (src / "a.xmp").write_bytes(b"original sidecar")
    program = """
import os, sys
from pathlib import Path
from otis_culling.transfers.copy_transaction import VerifiedCopyService
from otis_culling.transfers.plan import prepare_copy_plan
root = Path(sys.argv[1])
plan = prepare_copy_plan(root / "source", root / "export", ["a.jpg"])
def stop(stage, member):
    if stage == sys.argv[2]:
        os._exit(46)
VerifiedCopyService(root / "journal", fault_hook=stop).commit(plan)
"""
    stopped = subprocess.run([sys.executable, "-c", program, str(tmp_path), stage], timeout=30)
    assert stopped.returncode == 46
    service = MoveService(tmp_path / "journal", tmp_path / "vault")
    ((key, (plan, state)),) = service.inventory().items()
    assert state == "COPY_INTERRUPTED"
    dest = tmp_path / "export"
    existing = dest / "a.jpg"
    identity = existing.stat().st_ino
    assert not (dest / "a.xmp").exists()
    assert service.recover_one(key, confirmation_id=key, expected_plan=plan).status == expected
    assert existing.stat().st_ino == identity
    assert existing.read_bytes() == (src / "a.jpg").read_bytes() == b"original jpeg"
    assert (src / "a.xmp").read_bytes() == b"original sidecar"
    if expected == "COMMITTED":
        assert (dest / "a.xmp").read_bytes() == b"original sidecar"
    else:
        assert not (dest / "a.xmp").exists()
