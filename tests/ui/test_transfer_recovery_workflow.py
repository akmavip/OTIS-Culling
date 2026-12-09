"""Actual Qt recovery workflow on disposable photo families."""
from dataclasses import replace
from threading import Event

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from otis_culling.app import MainWindow
from otis_culling.desktop.transfer_dialog import (
    CopyWorker, RecoveryWorker, TransferPlanDialog, has_recovery_transactions,
)
from otis_culling.transfers.copy_transaction import VerifiedCopyService
from otis_culling.transfers.move_transaction import MoveService
from otis_culling.transfers.plan import prepare_copy_plan


def _copy_interrupted(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for name in ("portrait.jpg", "portrait.cr3", "portrait.xmp"):
        (source / name).write_bytes((name.encode() + b" fixture") * 20)
    plan = prepare_copy_plan(source, tmp_path / "output", ["portrait.jpg"])
    data = tmp_path / "app"
    def stop(stage, member):
        if stage == "PUBLISHED":
            raise OSError("synthetic interruption")
    outcome = VerifiedCopyService(data / "transfer_journals", fault_hook=stop).commit(plan)
    assert outcome.status == "PARTIAL"
    return plan, data


def test_copy_recovery_previews_files_and_needs_confirmation(qtbot, tmp_path, monkeypatch):
    plan, data = _copy_interrupted(tmp_path)
    snapshot = {m.source_path: m.source_path.read_bytes() for m in plan.members}
    published = {p.name: p.read_bytes() for p in plan.dest_root.iterdir()}
    assert has_recovery_transactions(data / "transfer_journals")
    dialog = TransferPlanDialog(source_root=None, records=[], app_data_dir=data)
    qtbot.addWidget(dialog)
    assert dialog.recovery_selector.count() == 1
    assert dialog.table.rowCount() == len(plan.members)
    assert dialog.table.item(0, 0).text() == str(plan.members[0].source_path)
    assert dialog.table.item(0, 3).text() == plan.members[0].sha256_hex
    assert dialog.resume_button.isEnabled()
    assert "COPY" in dialog.resume_button.text()
    assert not dialog.rollback_button.isEnabled()
    assert {p.name: p.read_bytes() for p in plan.dest_root.iterdir()} == published
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.No)
    dialog.resume_button.click()
    assert dialog.copy_worker is None
    assert {p.name: p.read_bytes() for p in plan.dest_root.iterdir()} == published
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    dialog.resume_button.click()
    qtbot.waitUntil(lambda: dialog.recovery_result is not None, timeout=15000)
    assert dialog.recovery_result.status == "COMMITTED"
    assert not dialog.copy_worker.isRunning()
    assert not dialog.preview_button.isEnabled()
    assert dialog.open_folder_button.isEnabled()
    assert {m.source_path: m.source_path.read_bytes() for m in plan.members} == snapshot
    assert all(m.source_path.read_bytes() == m.destination_path.read_bytes() for m in plan.members)
    assert not has_recovery_transactions(data / "transfer_journals")


def test_degraded_move_inventory_only_then_restore_preview(qtbot, tmp_path, monkeypatch):
    copy, data = _copy_interrupted(tmp_path)
    # Use a separate transaction and output for a controlled MOVE interruption.
    plan = replace(prepare_copy_plan(copy.source_root, tmp_path / "move-output",
                                    ["portrait.jpg"]), mode="MOVE")
    def stop(stage, member):
        if stage == "SOURCE_REMOVED":
            raise OSError("synthetic source cleanup interruption")
    service = MoveService(data / "transfer_journals", data / "transfer_vault",
                          experimental_enabled=True, fault_hook=stop)
    assert service.commit(plan, confirmation_id=plan.tx_id).status == "PARTIAL"
    journal = data / "transfer_journals" / (plan.tx_id + ".jsonl")
    with journal.open("ab") as stream:
        stream.write(b'{"seq":')
    damaged_bytes = journal.read_bytes()
    missing = [m for m in plan.members if not m.source_path.exists()]
    assert missing
    dialog = TransferPlanDialog(source_root=None, records=[], app_data_dir=data)
    qtbot.addWidget(dialog)
    for i in range(dialog.recovery_selector.count()):
        current = dialog.recovery_selector.itemData(i)
        if current and current[0] and current[0].tx_id == plan.tx_id:
            dialog.recovery_selector.setCurrentIndex(i)
            break
    else:
        pytest.fail("Damaged MOVE must be discoverable in recovery UI")
    assert dialog.recovery_selector.currentData()[1] == "DEGRADED_RESTORE_ONLY"
    assert dialog.table.rowCount() == len(plan.members)
    assert dialog.resume_button.isEnabled()
    assert not dialog.rollback_button.isEnabled()
    assert all(not m.source_path.exists() for m in missing)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    dialog.resume_button.click()
    qtbot.waitUntil(lambda: dialog.recovery_result is not None, timeout=15000)
    assert dialog.recovery_result.status == "RECOVERED_DEGRADED"
    assert journal.read_bytes() == damaged_bytes
    assert all(m.source_path.read_bytes() == m.destination_path.read_bytes() for m in plan.members)


def test_main_window_opens_recovery_before_any_analysis(qtbot, tmp_path, monkeypatch):
    plan, data = _copy_interrupted(tmp_path)
    before = {p.name: p.read_bytes() for p in plan.dest_root.iterdir()}
    window = MainWindow(data_dir=data)
    qtbot.addWidget(window)
    opened = []
    monkeypatch.setattr(TransferPlanDialog, "exec",
                        lambda self: opened.append((self.source_root, self.recovery_selector.count())))
    qtbot.mouseClick(window.recovery_button, Qt.MouseButton.LeftButton)
    assert opened == [(None, 1)]
    assert not window.analysis_finished
    assert {p.name: p.read_bytes() for p in plan.dest_root.iterdir()} == before
    window.close()


@pytest.mark.parametrize("kind", ["copy", "recovery"])
def test_completed_signal_waits_until_transfer_thread_has_exited(qtbot, tmp_path, kind):
    plan, data = _copy_interrupted(tmp_path)
    entered, release = Event(), Event()
    base = CopyWorker if kind == "copy" else RecoveryWorker
    class SlowReturn(base):
        def run(self):
            super().run()
            entered.set()
            release.wait(5)
    if kind == "copy":
        worker = SlowReturn(plan, data / "transfer_journals")
    else:
        service = MoveService(data / "transfer_journals", data / "transfer_vault")
        worker = SlowReturn(service, plan, True, None)
    outcomes = []
    worker.completed.connect(outcomes.append)
    worker.start()
    try:
        qtbot.waitUntil(entered.is_set, timeout=15000)
        qtbot.wait(20)
        assert outcomes == [], "Result must not enable close while QThread is still active"
    finally:
        release.set()
        worker.wait(5000)
    qtbot.waitUntil(lambda: len(outcomes) == 1)
    assert outcomes[0].status == "COMMITTED"
    assert not worker.isRunning()
