"""OTIS filter draft, source-aware templates and immutable transfer preview."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QWidget

from otis_culling.app import SettingsDialog
from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.desktop.transfer_dialog import TransferPlanDialog
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints


def test_filter_controls_build_one_validated_draft(qtbot, tmp_path, monkeypatch):
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.source_folder = tmp_path / "Lễ cưới"
    old = CullingSettings()
    saved = []
    dialog = SettingsDialog(old, parent, commit=saved.append)
    qtbot.addWidget(dialog)
    dialog.show()
    slider, value, levels = dialog.ranges["duplicate"]
    levels[75].click()
    assert slider.value() == 75 and value.text() == "75" and levels[75].isChecked()
    slider.setValue(72)
    assert value.text() == "72" and not any(b.isChecked() for b in levels.values())
    dialog.count_choice.click()
    assert dialog.keep_count.isEnabled() and not dialog.keep_percent.isEnabled()
    dialog.keep_count.setValue(4)
    dialog.tilt.click()
    dialog.tilt_angle.setValue(8.5)
    dialog.target_box.setCurrentText("REJECT")
    dialog.transfer_mode.setCurrentText("COPY")
    assert dialog.templates.currentWidget() is dialog.reject_folder
    dialog.reject_folder.setText("{tên gốc} ")
    dialog.reject_folder.setCursorPosition(len(dialog.reject_folder.text()))
    dialog.date_token.click()
    date = datetime.now(timezone(timedelta(hours=7))).strftime("%d.%m.%Y")
    assert f"Lễ cưới {date}" in dialog.template_preview.text()
    dialog.destination.setText("relative-path")
    assert not dialog.done_button.isEnabled()
    dialog.accept()
    assert not saved and dialog.isVisible()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path / "Đích"))
    dialog.browse_destination.click()
    assert dialog.done_button.isEnabled()
    dialog.clear_destination.click()
    assert not dialog.destination.text() and dialog.done_button.isEnabled()
    dialog.done_button.click()
    assert saved == [replace(old, duplicate_sensitivity=72, keep_policy="COUNT", keep_count=4,
                             tilt_enabled=True, intentional_tilt_deg=8.5, transfer_target="REJECT",
                             transfer_mode="COPY", output_reject_template="{tên gốc} {ngày}")]
    assert old == CullingSettings()


def test_editing_destination_or_family_discards_plan_without_writes(qtbot, tmp_path):
    source = tmp_path / "Lễ cưới"
    source.mkdir()
    records = []
    for kept, name in ((True, "tốt.jpg"), (False, "lỗi.jpg")):
        path = source / name
        path.write_bytes(name.encode())
        record = PhotoAnalysis(PhotoAsset(name, path, source, name), PhotoDecision(name, override=kept), status="OK")
        record.source_fingerprints = capture_source_fingerprints((path,))
        records.append(record)
    base = tmp_path / "Đích"
    settings = CullingSettings(destination_root=base, transfer_target="REJECT", transfer_mode="COPY",
                               output_reject_template="{tên gốc} {ngày}")
    dialog = TransferPlanDialog(source_root=source, records=records, settings=settings, app_data_dir=tmp_path / "state")
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.selection_box.currentData() is False
    dialog.review_files.click()
    assert dialog.file_list.item(0).text() == "lỗi.jpg"
    assert dialog.preview_plan() and dialog.table.isVisible()
    assert dialog.plan.dest_root == base / dialog.folder_name.text()
    dialog.back_button.click()
    assert dialog.plan is None and dialog.configure.isVisible()
    dialog.folder_name.setText("../escape")
    assert not dialog.preview_plan()
    dialog.folder_name.setText("Ảnh lỗi")
    assert dialog.preview_plan() and dialog.plan.dest_root == base / "Ảnh lỗi"
    dialog.selection_box.setCurrentIndex(0)
    assert dialog.plan is None and dialog.folder_name.text() == "Lễ cưới da loc"
    dialog.mode_buttons["MOVE"].click()
    assert not dialog.preview_plan() and "MOVE" in dialog.summary_label.text()
    assert not base.exists() and {p.name for p in source.iterdir()} == {"tốt.jpg", "lỗi.jpg"}
