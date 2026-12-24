"""The completed review header and source label reflect the visible session."""
from PIL import Image, ImageDraw
from PySide6.QtCore import QItemSelectionModel, QTimer, Qt
from PySide6.QtWidgets import QApplication

from otis_culling.app import MainWindow, SettingsDialog


def _review(qtbot, tmp_path, *, duplicates):
    source = tmp_path / "photos"
    source.mkdir()
    frame = Image.new("RGB", (96, 80), (92, 120, 175))
    draw = ImageDraw.Draw(frame)
    for x in range(10, 95, 8):
        draw.line((x, 5, x, 74), fill=(30, 42, 58), width=2)
    for i in range(3):
        frame.save(source / f"{i}.jpg")
    window = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(window)
    window.show()
    window.settings.duplicate_sensitivity = 50 if duplicates else 0
    window.set_source_folder(source)
    qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    qtbot.mouseClick(window.analyze_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: window.analysis_finished, timeout=15000)
    return window


def _check_counts(window, rejected, kept):
    assert window.rej_btn.text() == f"Bỏ {rejected}"
    assert window.keep_btn.text() == f"Đạt {kept}"
    assert f"Bỏ {rejected} · Đạt {kept}" in window.status_label.text()


def test_completed_summary_tracks_single_batch_undo_and_redo(qtbot, tmp_path):
    window = _review(qtbot, tmp_path, duplicates=False)
    _check_counts(window, 0, 3)
    window.activateWindow()
    window.grid.setFocus()
    qtbot.waitUntil(lambda: window.isActiveWindow() and window.grid.hasFocus())
    window.grid.setCurrentIndex(window.model.index(0))
    qtbot.keyClick(window.grid, Qt.Key.Key_Space)
    _check_counts(window, 1, 2)

    window.grid.clearSelection()
    for row in (1, 2):
        window.grid.selectionModel().select(window.model.index(row), QItemSelectionModel.SelectionFlag.Select)
    qtbot.mouseClick(window.batch_reject_btn, Qt.MouseButton.LeftButton)
    _check_counts(window, 3, 0)
    qtbot.mouseClick(window.undo_button, Qt.MouseButton.LeftButton)
    _check_counts(window, 1, 2)
    qtbot.mouseClick(window.redo_button, Qt.MouseButton.LeftButton)
    _check_counts(window, 3, 0)


def test_completed_summary_tracks_real_settings_reclassification(qtbot, tmp_path):
    window = _review(qtbot, tmp_path, duplicates=True)
    _check_counts(window, 2, 1)

    def apply():
        dialog = next(widget for widget in QApplication.topLevelWidgets()
                      if isinstance(widget, SettingsDialog) and widget.isVisible())
        dialog.duplicate.setValue(0)
        dialog.accept()
        if dialog.isVisible():
            dialog.reject()

    QTimer.singleShot(0, apply)
    window.otis_actions.menu_actions["settings"].trigger()
    assert window.settings.duplicate_sensitivity == 0
    _check_counts(window, 0, 3)


def test_raw_only_reports_its_effective_source_and_independent_root(qtbot, tmp_path):
    source, independent = tmp_path / "source", tmp_path / "independent"
    source.mkdir()
    independent.mkdir()
    (source / "embedded.cr2").write_bytes(b"unsupported camera fixture")
    (independent / "external.raf").write_bytes(b"unsupported camera fixture")
    window = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(window)
    window.mode.setCurrentIndex(1)
    window.set_source_folder(source)
    qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    assert [asset.path.name for asset in window._preview_assets] == ["embedded.cr2"]
    assert window.raw_folder_label.text() == f"RAW: {source}"

    window.set_raw_folder(independent)
    qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    assert {asset.path.name for asset in window._preview_assets} == {"embedded.cr2", "external.raf"}
    assert window.raw_folder_label.text() == f"RAW: {independent}"


def test_unfinished_manual_review_keeps_cancellation_notice(qtbot, tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    Image.new("RGB", (40, 30), "blue").save(source / "photo.jpg")
    window = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(window)
    window.set_source_folder(source)
    qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    window.cancel_analysis()
    notice = window.status_label.text()
    asset_id = window.model.analyses[0].asset.asset_id

    assert window.set_manual_choice(asset_id, False) == 1
    assert not window.analysis_finished
    assert window.status_label.text() == notice
