"""C23/C30/C35 desktop journeys across a reopened run, native preview and report export."""
import csv
from dataclasses import replace
import json

import pytest
from PIL import Image
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.errors_page import ErrorDialog
from otis_culling.desktop.history_dialog import HistoryDialog
from otis_culling.desktop.transfer_dialog import TransferPlanDialog
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints


def interact_with_modal(open_action, expected_type, interact):
    """Run the dialog's real nested Qt event loop; surface assertions after closing it."""
    seen, errors = [], []

    def visit():
        dialog = QApplication.activeModalWidget()
        seen.append(dialog)
        try:
            assert isinstance(dialog, expected_type)
            interact(dialog)
        except Exception as exc:
            errors.append(exc)
        finally:
            if dialog is not None and dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, visit)
    open_action()
    assert len(seen) == 1
    if errors:
        raise errors[0]


@pytest.fixture
def reopened_run(qtbot, tmp_path):
    source = tmp_path / "Album"
    source.mkdir()
    window = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(window)
    window.show()
    records = []
    for name, kept in (("accepted", True), ("rejected", False)):
        path = source / (name + ".jpg")
        Image.new("RGB", (32, 32), "blue").save(path)
        asset = PhotoAsset(name, path, source, path.name)
        item = PhotoAnalysis(asset, PhotoDecision(name, override=kept, revision=3))
        item.source_fingerprints = capture_source_fingerprints((path,))
        item.diagnostics = ["GLOBAL_BLUR_REVIEW_ONLY"]
        records.append(item)
    settings = replace(window.settings, transfer_mode="COPY", destination_root=tmp_path / "export",
                       output_keep_template="{tên gốc} chosen", output_reject_template="{tên gốc} rejected")
    entry = window.session_catalog.record_run(source, None, source_mode="JPG_PLUS_RAW",
                                              records=records, settings=settings)
    interact_with_modal(window.open_history, HistoryDialog,
                        lambda dialog: qtbot.mouseClick(dialog.open_button, Qt.MouseButton.LeftButton))
    qtbot.waitUntil(lambda: not window._history_preview_worker.isRunning())
    assert window._active_catalog_run_id == entry.run_id
    assert window.settings.destination_root == tmp_path / "export"
    yield window, entry.run_id
    window.close()


def test_transfer_uses_reopened_settings_for_both_preview_destinations(qtbot, tmp_path, reopened_run):
    window, run_id = reopened_run
    base = tmp_path / "export"

    def preview(dialog):
        assert dialog.mode_box.currentText() == "COPY"
        assert dialog.destination_edit.text() == str(base)
        for index, name, kept in ((0, "chosen", True), (1, "rejected", False)):
            dialog.selection_box.setCurrentIndex(index)
            qtbot.mouseClick(dialog.preview_button, Qt.MouseButton.LeftButton)
            plan = dialog.plan
            assert plan is not None, dialog.summary_label.text()
            assert plan.run_id == run_id and plan.dest_root == base / ("Album " + name)
            assert plan.decisions == ((("accepted" if kept else "rejected"), 3, None, kept),)
            assert len(plan.members) == 1
            assert not base.exists()

    interact_with_modal(lambda: qtbot.mouseClick(window.transfer_button, Qt.MouseButton.LeftButton),
                        TransferPlanDialog, preview)


def test_errors_from_reopened_run_display_and_export_that_runs_trace(qtbot, tmp_path, reopened_run):
    window, run_id = reopened_run
    window.review_history.record_many([("accepted", None, True)], run_id=run_id)
    target = tmp_path / "run-diagnostics.json"

    def export(dialog):
        trace = dialog.details["trace"]
        assert trace["scope"] == "saved_run" and trace["run_id"] == run_id
        assert len(trace["analysis"]) == 2 and len(trace["manual_decisions"]) == 1
        assert "GLOBAL_BLUR_REVIEW_ONLY" in dialog.detail_text.toPlainText()
        assert dialog.export_to(target)

    interact_with_modal(lambda: qtbot.mouseClick(window.errors_button, Qt.MouseButton.LeftButton),
                        ErrorDialog, export)
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["run_id"] == saved["details"]["trace"]["run_id"] == run_id


@pytest.mark.parametrize("extension", ["json", "csv"])
def test_error_export_envelope_preserves_linked_run_id(qtbot, tmp_path, extension):
    run_id = "e788af39-07ce-441a-b06c-f75fe04ba65e"
    dialog = ErrorDialog(code="SOURCE_DIAGNOSTICS", message="Test", app_data_dir=tmp_path,
                         details={"trace": {"scope": "saved_run", "run_id": run_id}})
    qtbot.addWidget(dialog)
    target = tmp_path / ("report." + extension)
    assert dialog.export_to(target)
    if extension == "json":
        assert json.loads(target.read_text(encoding="utf-8"))["run_id"] == run_id
    else:
        with target.open(encoding="utf-8-sig", newline="") as stream:
            assert {row["run_id"] for row in csv.DictReader(stream)} == {run_id}


def test_second_window_review_invalidates_first_windows_copy_confirmation(qtbot, tmp_path, monkeypatch, reopened_run):
    window, run_id = reopened_run
    second = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(second)
    interact_with_modal(second.open_history, HistoryDialog, lambda dialog: dialog.open_button.click())
    qtbot.waitUntil(lambda: not second._history_preview_worker.isRunning())
    assert second._active_catalog_run_id == run_id

    def another_review_before_yes(*_):
        assert second._record_review([second.model.find("accepted")], False) == 1
        durable = next(r for r in window.session_catalog.load_run(run_id) if r.asset.asset_id == "accepted")
        assert durable.decision.override is False and durable.decision.revision == 4
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", another_review_before_yes)

    def confirm(dialog):
        assert dialog.preview_plan() and dialog.plan.decisions == (("accepted", 3, None, True),)
        started = dialog.confirm_copy()
        if started:
            qtbot.waitUntil(lambda: dialog.transfer_result is not None)
        assert not started and dialog.plan is None
        assert not (tmp_path / "export").exists()

    try:
        interact_with_modal(window.open_transfer, TransferPlanDialog, confirm)
    finally:
        second.close()


def test_forgotten_run_cannot_be_previewed_from_stale_window(qtbot, tmp_path, reopened_run):
    window, run_id = reopened_run
    assert window.session_catalog.forget(run_id)
    def preview(dialog):
        assert not dialog.preview_plan()
        assert dialog.plan is None and not dialog.confirm_button.isEnabled()
    interact_with_modal(window.open_transfer, TransferPlanDialog, preview)
    assert not (tmp_path / "export").exists()
