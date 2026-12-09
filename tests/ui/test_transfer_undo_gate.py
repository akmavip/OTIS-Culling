from dataclasses import replace

from PySide6.QtWidgets import QMessageBox

from otis_culling.desktop.transfer_dialog import TransferPlanDialog
from otis_culling.transfers.move_transaction import MoveService
from otis_culling.transfers.plan import prepare_copy_plan
from test_transfer_dialog_functional import _fixture


def test_dialog_rejects_changed_decision_after_preview(qtbot, tmp_path, monkeypatch):
    source, item = _fixture(tmp_path)
    dest = tmp_path / "copy"
    dialog = TransferPlanDialog(source_root=source, records=[item], app_data_dir=tmp_path/"app")
    qtbot.addWidget(dialog)
    dialog.mode_box.setCurrentText("COPY")
    dialog.destination_edit.setText(str(dest))
    assert dialog.preview_plan()
    item.decision.set_manual(False)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    assert not dialog.confirm_copy()
    assert dialog.plan is None
    assert not dest.exists()


def test_restarted_dialog_rollback_requires_real_confirmation(qtbot, tmp_path, monkeypatch):
    source, item = _fixture(tmp_path)
    dest = tmp_path / "outside"
    appdata = tmp_path / "app"
    service = MoveService(appdata/"transfer_journals", appdata/"transfer_vault",
                          experimental_enabled=True)
    plan = replace(prepare_copy_plan(source, dest, [item.asset.path.name]), mode="MOVE")
    assert service.commit(plan, confirmation_id=plan.tx_id).status == "MOVE_COMMITTED"
    dialog = TransferPlanDialog(source_root=source, records=[], app_data_dir=appdata)
    qtbot.addWidget(dialog)
    assert dialog.rollback_button.isEnabled()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    dialog.rollback_button.click()
    assert not item.asset.path.exists()
    assert all(member.destination_path.is_file() for member in plan.members)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    dialog.rollback_button.click()
    qtbot.waitUntil(lambda: dialog.recovery_result is not None, timeout=15000)
    assert dialog.recovery_result.status == "RESTORED"
    assert all(member.source_path.is_file() and not member.destination_path.exists()
               for member in plan.members)


def test_missing_decision_fingerprints_require_new_analysis(qtbot, tmp_path):
    source, item = _fixture(tmp_path)
    item.source_fingerprints = {}
    dialog = TransferPlanDialog(source_root=source, records=[item], app_data_dir=tmp_path/"app")
    qtbot.addWidget(dialog)
    dialog.mode_box.setCurrentText("COPY")
    dialog.destination_edit.setText(str(tmp_path/"copy"))
    assert not dialog.preview_plan()
    assert dialog.plan is None
    assert not (tmp_path/"copy").exists()


def test_decision_time_member_edited_before_preview_is_rejected(qtbot, tmp_path):
    source, item = _fixture(tmp_path)
    (source/"wedding.xmp").write_bytes(b"changed after review")
    dialog = TransferPlanDialog(source_root=source, records=[item], app_data_dir=tmp_path/"app")
    qtbot.addWidget(dialog)
    dialog.mode_box.setCurrentText("COPY")
    dialog.destination_edit.setText(str(tmp_path/"copy"))
    assert not dialog.preview_plan()
    assert not (tmp_path/"copy").exists()


def test_dialog_resume_returns_missing_original_after_interruption(qtbot, tmp_path, monkeypatch):
    source, item = _fixture(tmp_path)
    dest = tmp_path/"dest"
    appdata = tmp_path/"app"
    plan = replace(prepare_copy_plan(source, dest, [item.asset.path.name]), mode="MOVE")

    def interrupt(stage, member):
        if stage == "SOURCE_REMOVED":
            raise OSError("interrupt")

    service = MoveService(appdata/"transfer_journals", appdata/"transfer_vault",
                          experimental_enabled=True, fault_hook=interrupt)
    assert service.commit(plan, confirmation_id=plan.tx_id).status == "PARTIAL"
    dialog = TransferPlanDialog(source_root=source, records=[], app_data_dir=appdata)
    qtbot.addWidget(dialog)
    assert dialog.resume_button.isEnabled()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    dialog.resume_button.click()
    assert any(not member.source_path.exists() for member in plan.members)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    dialog.resume_button.click()
    qtbot.waitUntil(lambda: dialog.recovery_result is not None, timeout=15000)
    assert dialog.recovery_result.status == "RECOVERED"
    assert all(member.source_path.is_file() for member in plan.members)


def test_startup_inventory_is_read_only_without_selected_source(qtbot, tmp_path):
    from otis_culling.desktop.transfer_dialog import has_recovery_transactions
    journal = tmp_path/"app"/"transfer_journals"
    assert not has_recovery_transactions(journal)
    dialog = TransferPlanDialog(source_root=None, records=[], app_data_dir=journal.parent)
    qtbot.addWidget(dialog)
    assert not dialog.preview_button.isEnabled()
    assert not journal.exists()


def test_consent_cannot_commit_if_decision_changes_while_question_open(qtbot, tmp_path, monkeypatch):
    source, item = _fixture(tmp_path)
    dest = tmp_path/"copy"
    dialog = TransferPlanDialog(source_root=source, records=[item], app_data_dir=tmp_path/"app")
    qtbot.addWidget(dialog)
    dialog.mode_box.setCurrentText("COPY")
    dialog.destination_edit.setText(str(dest))
    assert dialog.preview_plan()
    def delayed_consent(*args):
        item.decision.set_manual(False)
        return QMessageBox.StandardButton.Yes
    monkeypatch.setattr(QMessageBox, "question", delayed_consent)
    started = dialog.confirm_copy()
    if started:
        qtbot.waitUntil(lambda: dialog.transfer_result is not None)
    assert not started
    assert not dest.exists()
