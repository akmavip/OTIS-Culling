from pathlib import Path

import pytest
from PySide6.QtCore import QItemSelectionModel, QPoint

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis


@pytest.fixture
def window(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(window)
    window.show()
    return window


def record(asset_id, keep):
    path = Path(asset_id + ".jpg")
    decision = PhotoDecision(asset_id, auto_keep=keep)
    if not keep:
        decision.issues.add("BLUR")
    return PhotoAnalysis(PhotoAsset(asset_id, path, path.parent, path.name), decision, status="OK")


@pytest.mark.parametrize("width", [1024, 1366, 1440])
def test_native_actions_fit_and_gallery_has_room(window, qtbot, width):
    window.resize(width, 768)
    qtbot.waitUntil(lambda: window.width() == width)
    window.model.replace([record("one", False)])
    window._refresh_counters()
    window.rej_btn.click()
    qtbot.waitUntil(window.issue_buttons["BLUR"].isVisible)
    for button in (window.settings_button, window.transfer_button, window.view_list_btn,
                   window.rej_btn, window.issue_buttons["BLUR"]):
        assert button.isVisible()
        origin = button.mapTo(window, QPoint())
        assert window.rect().contains(origin)
        assert origin.x() + button.width() <= width
    assert window.grid.viewport().height() > 350
    assert window.analyze_button.isVisible()
    assert not window.rescan_button.isVisible()
    assert not window.pause_button.isVisible()
    assert not window.batch_keep_btn.isVisible()


def test_active_views_filters_and_selected_count_follow_native_state(window, qtbot):
    window.model.replace([record("a", False), record("b", True)])
    window._refresh_counters()
    window.view_list_btn.click()
    assert window.grid.display_mode == "LIST"
    assert window.view_list_btn.isChecked()
    window.grid.set_display_mode("GRID")
    assert window.view_grid_btn.isChecked()
    window.rej_btn.click()
    assert window.rej_btn.isChecked()
    window.issue_buttons["BLUR"].click()
    assert window.issue_buttons["BLUR"].isChecked()
    window.grid.selectionModel().select(window.model.index(0, 0), QItemSelectionModel.SelectionFlag.Select)
    qtbot.waitUntil(window.batch_keep_btn.isVisible)
    assert window.selected_count.text() == "Đã chọn 1 ảnh"
    window.clear_selection_button.click()
    assert not window.grid.selectedIndexes()
    qtbot.waitUntil(lambda: not window.batch_keep_btn.isVisible())
    window.all_btn.click()
    assert window.model.issue_filter == "ANY"
    assert window.model.rowCount() == 2
    assert window.issue_buttons["BLUR"].isVisible()
    assert window.issue_buttons["BLUR"].text() == "Mờ / rung 1"


def test_window_shows_one_main_analysis_action_for_each_stage(window, qtbot):
    assert window.windowTitle() == "OTIS_CULLING"
    window.analysis_finished = True
    window._refresh_counters()
    assert window.rescan_button.isVisible()
    assert not window.analyze_button.isVisible()
    window.analysis_finished = False
    window.cancel_button.setEnabled(True)
    window.pause_button.setEnabled(True)
    qtbot.waitUntil(window.pause_button.isVisible)
    assert window.cancel_button.isVisible()
    assert not window.resume_button.isVisible()
    window.pause_button.setEnabled(False)
    window.resume_button.setEnabled(True)
    qtbot.waitUntil(window.resume_button.isVisible)
    assert not window.pause_button.isVisible()
