"""All transfer fault fixtures are created under pytest's temporary directory."""
from dataclasses import replace
import os
from pathlib import Path
import shutil

import pytest

from otis_culling.transfers.copy_transaction import VerifiedCopyService
from otis_culling.transfers.move_transaction import MoveService
from otis_culling.transfers.plan import prepare_copy_plan
from otis_culling.transfers.preflight import TransferPreflightError
from test_move_recovery_fault_matrix import _setup


def test_family_added_after_preview_requires_fresh_plan(tmp_path):
    source, dest, plan, service, before = _setup(tmp_path)
    (source / "DC1.nef").write_bytes(b"late companion")
    result = service.commit(plan, confirmation_id=plan.tx_id)
    assert result.status != "MOVE_COMMITTED"
    assert not dest.exists()
    assert all((source / name).exists() for name in before)


def test_preflight_insufficient_space_makes_no_writes(tmp_path, monkeypatch):
    source, dest, plan, service, before = _setup(tmp_path)
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: usage._replace(free=1))
    with pytest.raises(TransferPreflightError, match="SPACE"):
        prepare_copy_plan(source, dest, ["DC1.jpg"])
    assert not dest.exists()


def test_equal_content_replacement_after_preview_is_preserved(tmp_path):
    source, dest, plan, service, before = _setup(tmp_path)
    member = plan.members[0]
    replacement = source / "replacement.tmp"
    replacement.write_bytes(member.source_path.read_bytes())
    os.utime(replacement, ns=(member.mtime_ns, member.mtime_ns))
    os.replace(replacement, member.source_path)
    result = service.commit(plan, confirmation_id=plan.tx_id)
    assert result.status != "MOVE_COMMITTED"
    assert member.source_path.is_file()
    assert not dest.exists()


def test_rollback_checks_full_persisted_manifest(tmp_path):
    source, destination, plan, service, before = _setup(tmp_path)
    assert service.commit(plan, confirmation_id=plan.tx_id).status == "MOVE_COMMITTED"
    incomplete = replace(plan, members=plan.members[:1])
    assert service.rollback(incomplete, confirmation_id=plan.tx_id).status == "CONFLICT_NEEDS_USER"
    assert all((destination / name).exists() for name in before)
    assert all(not (source / name).exists() for name in before)


def test_rollback_preserves_replaced_destination_even_when_bytes_match(tmp_path):
    source, destination, plan, service, before = _setup(tmp_path)
    assert service.commit(plan, confirmation_id=plan.tx_id).status == "MOVE_COMMITTED"
    target = plan.members[0].destination_path
    fresh = destination / "external.tmp"
    fresh.write_bytes(target.read_bytes())
    os.replace(fresh, target)
    assert service.rollback(plan, confirmation_id=plan.tx_id).status == "CONFLICT_NEEDS_USER"
    assert all((destination / name).exists() for name in before)


@pytest.mark.parametrize("checkpoint", [
    "MOVE_PREPARED", "TEMP_WRITTEN", "ITEM_VERIFIED", "PUBLISHED",
    "BEFORE_SOURCE_REMOVAL", "BEFORE_MOVE_COMMIT",
])
def test_interruptions_restore_original_family_on_restart(tmp_path, checkpoint):
    source, dest, plan, service, before = _setup(tmp_path)

    class SimulatedShutdown(BaseException):
        pass

    def stop(stage, member):
        if stage == checkpoint:
            raise SimulatedShutdown()

    crashing = MoveService(service.journal_root, service.vault_root,
                           experimental_enabled=True, fault_hook=stop)
    with pytest.raises(SimulatedShutdown):
        crashing.commit(plan, confirmation_id=plan.tx_id)
    outcome = service.recover_one(plan.tx_id, confirmation_id=plan.tx_id, expected_plan=plan)
    assert outcome.status in ("RECOVERED", "SOURCE_INTACT"), outcome.diagnostic
    assert all((source / name).is_file() for name in before)


def test_journal_replay_rebuilds_committed_state_without_recopying(tmp_path):
    import sqlite3
    from otis_culling.transfers.journal import TransferJournal

    source, dest, plan, service, before = _setup(tmp_path)
    copy = replace(plan, mode="COPY", decisions=(("DC1", 4, "group-a"),))
    result = VerifiedCopyService(service.journal_root).commit(copy)
    assert result.status == "COMMITTED"
    index = service.journal_root / "transactions.sqlite3"
    assert index.is_file()
    index.unlink()  # synthetic, reconstructible app data
    TransferJournal(service.journal_root, plan.tx_id)
    with sqlite3.connect(index) as db:
        row = db.execute("SELECT stage, seq FROM transactions WHERE tx_id=?", (plan.tx_id,)).fetchone()
    assert row[0] == "COMMITTED" and row[1] > len(plan.members)
    assert '"group-a"' in (service.journal_root / (plan.tx_id + ".jsonl")).read_text()
    assert all((dest / name).is_file() and (source / name).is_file() for name in before)


def test_windows_junction_ancestor_is_rejected_before_preview(tmp_path):
    import subprocess
    target = tmp_path / "ordinary"
    target.mkdir()
    alias = tmp_path / "linked"
    subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(alias), str(target)],
                   check=True, capture_output=True)
    source, dest, plan, service, before = _setup(tmp_path)
    with pytest.raises(TransferPreflightError, match="REPARSE"):
        prepare_copy_plan(source, alias / "copy", ["DC1.jpg"])
    assert not (target / "copy").exists()


def test_readonly_source_family_stays_recoverable(tmp_path):
    import stat
    source, dest, plan, service, before = _setup(tmp_path)
    target = plan.members[-1].source_path
    target.chmod(stat.S_IREAD)
    try:
        result = service.commit(plan, confirmation_id=plan.tx_id)
        assert result.status != "MOVE_COMMITTED"
        assert all((source / name).is_file() for name in before)
    finally:
        target.chmod(stat.S_IWRITE | stat.S_IREAD)


def test_no_space_during_publication_preserves_source(tmp_path, monkeypatch):
    import errno
    source, dest, plan, service, before = _setup(tmp_path)
    from otis_culling.transfers import windows_locks
    original = windows_locks.rename_verified_handle

    def fail_publish(staging, final):
        if Path(final).parent == dest:
            raise OSError(errno.ENOSPC, "synthetic destination full")
        return original(staging, final)

    monkeypatch.setattr(windows_locks, "rename_verified_handle", fail_publish)
    result = service.commit(plan, confirmation_id=plan.tx_id)
    assert result.status != "MOVE_COMMITTED"
    assert all((source / name).is_file() for name in before)
    assert not list(dest.glob("DC1.*"))


def test_real_process_exit_during_cleanup_restarts_from_disk(tmp_path):
    import subprocess
    import sys
    source, dest, plan, service, before = _setup(tmp_path)
    script = """
from dataclasses import replace
from pathlib import Path
import os, sys
from otis_culling.transfers.plan import prepare_copy_plan
from otis_culling.transfers.move_transaction import MoveService
root = Path(sys.argv[1])
plan = replace(prepare_copy_plan(root/'source', root/'output', ['DC1.jpg']), mode='MOVE')
def stop(stage, member):
    if stage == 'SOURCE_REMOVED':
        os._exit(47)
MoveService(root/'journal', root/'vault', experimental_enabled=True, fault_hook=stop).commit(
    plan, confirmation_id=plan.tx_id)
"""
    child = subprocess.run([sys.executable, "-c", script, str(tmp_path)],
                           timeout=30, capture_output=True)
    assert child.returncode == 47, child.stderr
    assert any(not (source/name).is_file() for name in before)
    ((tx_id, (saved, state)),) = service.inventory().items()
    assert state == "INTERRUPTED"
    assert service.recover_one(tx_id, confirmation_id=tx_id, expected_plan=saved).status == "RECOVERED"
    from hashlib import sha256
    assert {p.name: sha256(p.read_bytes()).hexdigest() for p in source.iterdir()} == before


def test_rollback_restart_claims_only_recorded_destinations(tmp_path):
    source, dest, plan, service, before = _setup(tmp_path)
    assert service.commit(plan, confirmation_id=plan.tx_id).status == "MOVE_COMMITTED"

    class Shutdown(BaseException):
        pass

    def interrupt(stage, member):
        if stage == "DESTINATION_REMOVED":
            raise Shutdown()

    interrupted = MoveService(service.journal_root, service.vault_root, fault_hook=interrupt)
    with pytest.raises(Shutdown):
        interrupted.rollback(plan, confirmation_id=plan.tx_id)
    assert service.recover_one(plan.tx_id, confirmation_id=plan.tx_id, expected_plan=plan).status == "RESTORED"
    assert all((source/name).is_file() and not (dest/name).exists() for name in before)


def test_active_move_pins_directory_and_destination_during_family_cleanup(tmp_path):
    source, dest, plan, service, before = _setup(tmp_path)
    checked = []
    def observe(stage, member):
        if stage == "BEFORE_SOURCE_REMOVAL":
            with pytest.raises(PermissionError):
                dest.rename(dest.with_name("renamed"))
            with pytest.raises(PermissionError):
                with plan.members[-1].destination_path.open("r+b"):
                    pass
            checked.append(stage)
    active = MoveService(service.journal_root, service.vault_root,
                         experimental_enabled=True, fault_hook=observe)
    outcome = active.commit(plan, confirmation_id=plan.tx_id)
    assert outcome.status == "MOVE_COMMITTED", outcome.diagnostic
    assert checked == ["BEFORE_SOURCE_REMOVAL"]


def test_volume_disappears_before_cleanup_leaves_originals(tmp_path):
    source, dest, plan, service, before = _setup(tmp_path)
    detached = tmp_path / "disconnected"
    def disconnect(stage, member):
        if stage == "RECOVERY_VAULT_VERIFIED":
            dest.rename(detached)
    active = MoveService(service.journal_root, service.vault_root,
                         experimental_enabled=True, fault_hook=disconnect)
    assert active.commit(plan, confirmation_id=plan.tx_id).status != "MOVE_COMMITTED"
    assert all((source / name).is_file() for name in before)
    assert not dest.exists()


def test_native_cross_volume_on_configured_test_volume(tmp_path):
    import tempfile
    alternate = os.environ.get("OTIS_CULLING_TEST_SECOND_VOLUME_TEMP")
    if not alternate:
        pytest.skip("No separate test volume configured")
    root = Path(alternate)
    assert root.is_dir() and root.stat().st_dev != tmp_path.stat().st_dev
    with tempfile.TemporaryDirectory(dir=root, prefix="otis-culling-synthetic-") as out:
        source, _, plan, service, before = _setup(tmp_path)
        target = Path(out) / "export"
        plan = replace(prepare_copy_plan(source, target, ["DC1.jpg"]), mode="MOVE")
        assert service.commit(plan, confirmation_id=plan.tx_id).status == "MOVE_COMMITTED"
        assert service.rollback(plan, confirmation_id=plan.tx_id).status == "RESTORED"
        assert all((source / name).exists() for name in before)


def test_index_failure_after_journal_publish_never_authorizes_source_cleanup(tmp_path, monkeypatch):
    import sqlite3
    from otis_culling.transfers.journal import TransferJournal, read_events
    source, dest, plan, service, before = _setup(tmp_path)
    update = TransferJournal._index
    def fail_after_flush(journal, event):
        if event["stage"] == "PUBLISHED":
            raise sqlite3.OperationalError("simulated index write failure")
        return update(journal, event)
    monkeypatch.setattr(TransferJournal, "_index", fail_after_flush)
    assert service.commit(plan, confirmation_id=plan.tx_id).status == "PARTIAL"
    assert all((source/name).is_file() for name in before)
    rows = read_events(service.journal_root, plan.tx_id + "-destination")
    assert "PUBLISHED" in [event["stage"] for event in rows]
    assert all("SOURCE_REMOVED" != e["stage"] for e in read_events(service.journal_root, plan.tx_id))


def test_windows_copy_pins_staging_file_through_publication(tmp_path):
    source, dest, plan, service, before = _setup(tmp_path)
    observed = []
    def on_verified(stage, member):
        if stage == "TEMP_VERIFIED":
            staging, = list(member.destination_path.parent.glob(".otis-culling-tx-*.tmp"))
            with pytest.raises(PermissionError):
                with staging.open("r+b"):
                    pass
            observed.append(member.relative_path)
    outcome = VerifiedCopyService(service.journal_root, fault_hook=on_verified).commit(
        replace(plan, mode="COPY"))
    assert outcome.status == "COMMITTED", outcome.diagnostic
    assert set(observed) == set(before)


def test_move_accounts_for_both_destination_and_vault_on_same_volume(tmp_path, monkeypatch):
    source, dest, plan, service, before = _setup(tmp_path)
    total = sum(item.size_bytes for item in plan.members)
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage._replace(free=total+1))
    result = service.commit(plan, confirmation_id=plan.tx_id)
    assert result.status != "MOVE_COMMITTED"
    assert not dest.exists()
    assert all((source/name).exists() for name in before)


def test_existing_nested_output_acl_denial_is_detected_at_preview(tmp_path):
    import csv
    import subprocess
    source = tmp_path/"source"
    (source/"sub").mkdir(parents=True)
    photo = source/"sub"/"scene.jpg"
    photo.write_bytes(b"synthetic")
    destination = tmp_path/"output"
    blocked = destination/"sub"
    blocked.mkdir(parents=True)
    user = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"], text=True)
    sid = next(csv.reader(user.splitlines()))[1]
    subprocess.run(["icacls", str(blocked), "/deny", "*" + sid + ":(WD)"],
                   capture_output=True, check=True)
    try:
        with pytest.raises(TransferPreflightError, match="WRITABLE"):
            prepare_copy_plan(source, destination, ["sub/scene.jpg"])
    finally:
        subprocess.run(["icacls", str(blocked), "/remove:d", "*" + sid],
                       capture_output=True, check=True)
    assert photo.read_bytes() == b"synthetic"
    assert list(blocked.iterdir()) == []


def test_touch_after_backup_preserves_changed_source_revision(tmp_path):
    source, dest, plan, service, before = _setup(tmp_path)
    item = plan.members[-1]
    def source_changed(stage, member):
        if stage == "RECOVERY_VAULT_VERIFIED":
            os.utime(item.source_path, ns=(item.mtime_ns, item.mtime_ns + 2_000_000_000))
    active = MoveService(service.journal_root, service.vault_root,
                         experimental_enabled=True, fault_hook=source_changed)
    assert active.commit(plan, confirmation_id=plan.tx_id).status != "MOVE_COMMITTED"
    assert all((source/name).is_file() for name in before)
