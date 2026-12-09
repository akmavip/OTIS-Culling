from PySide6.QtCore import Qt

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.history_dialog import HistoryDialog
from otis_culling.desktop.transfer_dialog import TransferPlanDialog
from otis_culling.engine import PhotoAnalysis


def photo(root, name, *, issues=(), manual=None, status="OK"):
    path = root / (name + ".jpg")
    return PhotoAnalysis(PhotoAsset(name, path, root, path.name),
                         PhotoDecision(name, issues=set(issues), override=manual),
                         status=status, quality_evidence={"burst_v3": {"state": "SCENE"}})


def test_eye_review_counts_match_each_click_and_manual_choice(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.show()
    rows = [photo(tmp_path, str(i), issues={"EYE_UNCERTAIN"}) for i in range(14)]
    rows.extend(photo(tmp_path, str(i)) for i in range(14, 69))
    window._analysis_done(rows)
    assert window.keep_btn.text() == "Đạt 55"
    assert window.review_btn.text() == window.review_btn.accessibleName() == "Cần duyệt 14"
    assert "Cần duyệt 14" in window.status_label.text()
    assert "RAW" not in window.status_label.text()
    eye = window.issue_buttons["EYES_CLOSED"]
    window.rej_btn.click()
    assert eye.text() == "Mắt 0"
    eye.click()
    assert window.model.rowCount() == 0
    window.review_btn.click()
    assert window.model.issue_filter == "ANY"
    assert window.model.rowCount() == 14
    assert eye.isVisible() and eye.text() == "Mắt 14"
    eye.click()
    assert window.model.rowCount() == 14
    description = window.model.index(0, 0).data(Qt.ItemDataRole.AccessibleDescriptionRole)
    assert "Cần duyệt" in description and "Giữ lại" not in description
    window.view_large_btn.click()
    assert window.large_review.decision.text() == "Cần duyệt"
    assert "Máy chọn" not in window.large_review.badges.text()
    window.toggle_keep("0")
    assert window.review_btn.text() == "Cần duyệt 13" and eye.text() == "Mắt 13"
    window.keep_btn.click()
    assert window.model.rowCount() == 56 and eye.text() == "Mắt 1"
    eye.click()
    assert window.model.rowCount() == 1
    assert window.large_review.decision.text() == "Giữ lại"
    assert window.large_review.badges.text() == ""  # Đạt cards carry no tags
    assert window.undo_review() == 1
    assert window.model.rowCount() == 0 and eye.text() == "Mắt 0"


def test_unavailable_face_check_explains_badge_without_counting_closed_eyes(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtWidgets import QStyleOptionViewItem, QToolTip

    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.show()
    record = photo(tmp_path, "unmeasured", issues={"FACE_CHECK_UNAVAILABLE"})
    window.model.replace([record])
    window._refresh_counters()
    window.review_btn.click()
    assert window.model.rowCount() == 1 and window.review_btn.text() == "Cần duyệt 1"
    index = window.model.index(0, 0)
    grid = window.grid
    option = QStyleOptionViewItem()
    option.rect = grid.visualRect(index)
    (badge, _, area), = grid.card_delegate.badge_layout(option.rect, record.decision.issues)
    assert badge.compact_label == "Chưa đo mặt/mắt"
    tooltip = []
    monkeypatch.setattr(QToolTip, "showText", lambda _, text, *args: tooltip.append(text))
    point = area.center()
    event = QHelpEvent(QEvent.Type.ToolTip, point, grid.viewport().mapToGlobal(point))
    assert grid.card_delegate.helpEvent(event, grid, option, index)
    assert tooltip == []
    from otis_culling.desktop.issue_presentation import record_explanation
    from otis_culling.desktop.review_filters import MEANINGS
    assert "Chưa kiểm tra được mặt và mắt" in record_explanation(record)
    assert MEANINGS["FACE_CHECK_UNAVAILABLE"] == "Bộ đo mặt và mắt chưa trả được kết quả."
    eyes = window.issue_buttons["EYES_CLOSED"]
    assert eyes.text() == "Mắt 0"
    eyes.click()
    assert window.model.rowCount() == 0


def test_transfer_preview_lists_only_resolved_photos(qtbot, tmp_path):
    rows = [photo(tmp_path, "eye", issues={"EYE_UNCERTAIN"}),
            photo(tmp_path, "kept", issues={"EYE_UNCERTAIN"}, manual=True),
            photo(tmp_path, "rejected", manual=False)]
    dialog = TransferPlanDialog(source_root=tmp_path, records=rows, app_data_dir=tmp_path / "state",
                                records_provider=lambda: rows)
    qtbot.addWidget(dialog)
    for keep, name in [(True, "kept"), (False, "rejected")]:
        dialog.selection_box.setCurrentIndex(dialog.selection_box.findData(keep))
        dialog.review_files.setChecked(True)
        assert dialog.file_list.count() == 1 and dialog.file_list.item(0).text() == name + ".jpg"
        assert [row.asset.asset_id for row in dialog._selection()] == [name]


def test_reopened_review_is_separate_from_unscored_assets(qtbot, tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    for name in ("pair", "clean", "raw"):
        (root / (name + ".jpg")).touch()
    window.source_folder = root
    window._analysis_done([photo(root, "pair", issues={"PAIR_CONFLICT"}),
                           photo(root, "clean"), photo(root, "raw", status="UNSUPPORTED")])
    entry = window.session_catalog.list_runs()[0]
    history = HistoryDialog(window.session_catalog, window)
    assert "Cần duyệt 1" in history.runs_list.item(0).text()
    assert "1 cần duyệt" in window.otis_actions.history_counts.text()
    window.rej_btn.click()
    window.issue_buttons["EYES_CLOSED"].click()
    window.reopen_history_entry(entry)
    try:
        assert window.review_btn.text() == "Cần duyệt 1" and window.keep_btn.text() == "Đạt 1"
        assert window.model.active_filter == "ALL" and window.model.issue_filter == "ANY"
        assert "Đã mở lại 3 ảnh" in window.status_label.text()
        assert "Cần duyệt 1" in window.status_label.text()
        window.review_btn.click()
        assert window.model.rowCount() == 1
        assert window.model.get(window.model.index(0, 0)).asset.asset_id == "pair"
    finally:
        qtbot.waitUntil(lambda: not window._active_workers(), timeout=10000)
