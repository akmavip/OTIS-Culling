"""The Windows transfer UI exposes unambiguous names for editable controls."""
import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QAccessible, QHelpEvent
from PySide6.QtWidgets import QApplication, QHeaderView, QToolTip

from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.transfer_dialog import TransferPlanDialog
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.transfers.copy_transaction import VerifiedCopyService
from otis_culling.transfers.plan import prepare_copy_plan


def test_transfer_control_roles_names_and_popup_choices(qtbot, tmp_path):
    data = tmp_path / "state"
    source = tmp_path / "Album"
    source.mkdir()
    tx_ids = set()
    def stop_after_publish(stage, _member):
        if stage == "PUBLISHED":
            raise OSError("synthetic interruption")
    service = VerifiedCopyService(data / "transfer_journals", fault_hook=stop_after_publish)
    for label in ("one", "two"):
        path = source / (label + ".jpg")
        path.write_bytes(label.encode())
        plan = prepare_copy_plan(source, tmp_path / ("dest-" + label), [path.name])
        assert service.commit(plan).status == "PARTIAL"
        tx_ids.add(plan.tx_id)
    dialog = TransferPlanDialog(source_root=source, records=[], app_data_dir=data)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.back_button.click()
    expected = {
        dialog.destination_edit: (QAccessible.Role.EditableText, "Thư mục đích chuyển ảnh"),
        dialog.selection_box: (QAccessible.Role.ComboBox, "Nhóm ảnh cần chuyển"),
        dialog.mode_box: (QAccessible.Role.ComboBox, "Phương thức chuyển ảnh"),
        dialog.recovery_selector: (QAccessible.Role.ComboBox, "Giao dịch cần khôi phục"),
    }

    def accessible_controls():
        result = {}
        for widget in expected:
            interface = QAccessible.queryAccessibleInterface(widget)
            assert widget.isVisible() and interface is not None
            result[widget] = (interface.role(), interface.text(QAccessible.Text.Name))
        return result

    def choose_second_option(combo, expected_options):
        qtbot.mouseClick(combo, Qt.MouseButton.LeftButton)
        view = combo.view()
        qtbot.waitUntil(view.isVisible)
        options = [view.model().index(row, 0).data() for row in range(view.model().rowCount())]
        assert options == expected_options
        qtbot.keyClick(view, Qt.Key.Key_End)
        qtbot.keyClick(view, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: not view.isVisible())
        assert combo.currentIndex() == 1

    assert accessible_controls() == expected
    qtbot.keyClicks(dialog.destination_edit, "export")
    assert dialog.destination_edit.text() == "export"
    choose_second_option(dialog.selection_box, ["Ảnh đạt (KEEP)", "Ảnh lỗi (REJECT)"])
    assert dialog.mode_box.currentText() == "MOVE"
    choose_second_option(dialog.mode_box, ["MOVE", "COPY"])
    assert dialog.selection_box.currentData() is False
    recovery_options = [dialog.recovery_selector.itemText(i) for i in range(2)]
    assert {label.split(" · ")[-1] for label in recovery_options} == tx_ids
    choose_second_option(dialog.recovery_selector, recovery_options)
    dialog.back_button.click()
    assert accessible_controls() == expected
    assert dialog.mode_box.currentText() == "COPY" and dialog.plan is None


@pytest.mark.parametrize("recovery", [False, True])
def test_plan_table_full_values_survive_elision_and_resizing(qtbot, tmp_path, recovery):
    app_data = tmp_path / "state"
    source = tmp_path / "a-long-source-album-name"
    source.mkdir()
    path = source / "the-reviewed-portrait.jpg"
    path.write_bytes(b"synthetic family member")
    asset = PhotoAsset("portrait", path, source, path.name)
    record = PhotoAnalysis(asset, PhotoDecision(asset.asset_id))
    record.source_fingerprints = capture_source_fingerprints((path,))
    dialog = TransferPlanDialog(source_root=source, records=[record], app_data_dir=app_data)
    qtbot.addWidget(dialog)
    dialog.mode_box.setCurrentText("COPY")
    dialog.destination_edit.setText(str(tmp_path / "long-destination-album"))
    assert dialog.preview_plan()
    plan = dialog.plan
    if recovery:
        def stop_after_publish(stage, _member):
            if stage == "PUBLISHED":
                raise OSError("synthetic interruption")
        outcome = VerifiedCopyService(app_data / "transfer_journals", fault_hook=stop_after_publish).commit(plan)
        assert outcome.status == "PARTIAL"
        dialog = TransferPlanDialog(source_root=None, records=[], app_data_dir=app_data)
        qtbot.addWidget(dialog)
        assert dialog.recovery_selector.count() == 1
    dialog.resize(760, 500)
    dialog.show()
    table = dialog.table
    member, = plan.members
    expected = [str(member.source_path), str(member.destination_path), str(member.size_bytes), member.sha256_hex]
    assert table.rowCount() == 1
    for col, full in enumerate(expected):
        index = table.model().index(0, col)
        assert index.data(Qt.ItemDataRole.DisplayRole) == full
        assert index.data(Qt.ItemDataRole.ToolTipRole) == full
        assert table.horizontalHeader().sectionResizeMode(col) == QHeaderView.ResizeMode.Interactive
    assert table.textElideMode() == Qt.TextElideMode.ElideMiddle
    assert table.columnWidth(0) >= 200 and table.columnWidth(1) >= 200 and table.columnWidth(3) >= 160
    header = table.horizontalHeader()
    header.resizeSection(0, 120)
    assert table.columnWidth(0) == 120
    cell = table.visualRect(table.model().index(0, 0)).center()
    event = QHelpEvent(QEvent.Type.ToolTip, cell, table.viewport().mapToGlobal(cell))
    QApplication.sendEvent(table.viewport(), event)
    assert QToolTip.text() == expected[0]
    QToolTip.hideText()
