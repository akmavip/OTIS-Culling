"""ACT061/062: top-left batch selection and equivalent keyboard card controls."""
from copy import deepcopy
from io import BytesIO

from PIL import Image
import pytest
from PySide6.QtCore import QPoint, QRect, QRectF, QItemSelectionModel, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QLineEdit, QStyle, QStyleOptionViewItem, QVBoxLayout, QWidget

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid, PhotoListModel


def _record(root, *, keep=True, grouped=False):
    stream = BytesIO()
    Image.new("RGB", (160, 120), (60, 150, 220)).save(stream, format="PNG")
    path = root / "synthetic-card.png"
    path.write_bytes(stream.getvalue())
    decision = PhotoDecision("photo", auto_keep=keep,
                             group_id="group" if grouped else None,
                             machine_rank=1 if grouped else None)
    return PhotoAnalysis(PhotoAsset("photo", path, root, path.name), decision,
                         status="OK", thumbnail_png=stream.getvalue())


def _grid(qtbot, record):
    model = PhotoListModel()
    model.replace([record])
    grid = PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(620, 460)
    grid.show()
    qtbot.waitUntil(lambda: grid.visualRect(model.index(0)).isValid())
    return grid


class ControlPainter(QPainter):
    """Record actual Qt paint operations while rendering into a real image."""
    def __init__(self, image):
        super().__init__(image)
        self.ellipses = []
        self.labels = []

    def drawEllipse(self, rect):
        self.ellipses.append(QRectF(rect))
        return super().drawEllipse(rect)

    def drawText(self, rect, *args):
        self.labels.append((QRectF(rect), args[-1]))
        return super().drawText(rect, *args)


def _render(grid, state):
    index = grid.model().index(0)
    option = QStyleOptionViewItem()
    option.rect = grid.visualRect(index)
    option.state = state
    canvas = QImage(grid.viewport().size(), QImage.Format.Format_ARGB32)
    canvas.fill(QColor("#060606"))
    painter = ControlPainter(canvas)
    try:
        grid.card_delegate.paint(painter, option, index)
        circles, labels = painter.ellipses[:], painter.labels[:]
    finally:
        painter.end()
    return canvas, circles, labels


@pytest.mark.parametrize("size", (130, 194, 308))
def test_act061_top_left_circle_paint_and_hit_match_without_group_overlap(qtbot, tmp_path, size):
    grid = _grid(qtbot, _record(tmp_path, grouped=True))
    grid.set_thumbnail_size(size)
    grid.clearFocus()
    index = grid.model().index(0)
    inner = grid.card_delegate.image_rect(grid.visualRect(index))
    _, circles, labels = _render(grid, QStyle.StateFlag.State_MouseOver)
    assert circles == [QRectF(inner.x() + 5, inner.y() + 5, 23, 23)]
    circle = circles[0]
    tag, = [rect for rect, text in labels if text.startswith("Máy chọn #")]
    assert not circle.intersects(tag), "Selection and group review must remain distinct controls"
    assert grid._hit_card_action(index, circle.center().toPoint()) == "select"
    assert grid._hit_card_action(index, tag.center().toPoint()) == "group"


def test_act061_grouped_card_top_left_circle_only_toggles_selection(qtbot, tmp_path):
    record = _record(tmp_path, grouped=True)
    grid = _grid(qtbot, record)
    groups, keep, opened, manual = [], [], [], []
    grid.groupRequested.connect(groups.append)
    grid.keepRequested.connect(keep.append)
    grid.openRequested.connect(opened.append)
    grid.manualDecisionRequested.connect(lambda *args: manual.append(args))
    before = deepcopy(record.decision)
    inner = grid.card_delegate.image_rect(grid.visualRect(grid.model().index(0)))
    point = QPoint(inner.x() + 16, inner.y() + 16)
    qtbot.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert [index.row() for index in grid.selectedIndexes()] == [0]
    qtbot.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert grid.selectedIndexes() == []
    assert not groups and not keep and not opened and not manual
    assert record.decision == before


@pytest.mark.parametrize("keep,counts", ((True, ("Tất cả 1", "Lỗi 0", "Đạt 1")),
                                        (False, ("Tất cả 1", "Lỗi 1", "Đạt 0"))))
def test_act061_selection_keeps_image_decision_and_counters_unchanged(qtbot, tmp_path, keep, counts):
    window = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(window)
    record = _record(tmp_path, keep=keep)
    window.model.replace([record])
    window._refresh_counters()
    window.show()
    grid = window.grid
    qtbot.waitUntil(lambda: grid.visualRect(window.model.index(0)).isValid())
    inner = grid.card_delegate.image_rect(grid.visualRect(window.model.index(0)))
    point = QPoint(inner.x() + 16, inner.y() + 16)
    original_bytes = record.asset.path.read_bytes()
    original_preview = grid.card_delegate._thumbnail_image(record).copy()
    for expected_selection in (1, 0):
        qtbot.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=point)
        assert len(grid.selectedIndexes()) == expected_selection
        assert tuple(button.text() for button in (window.all_btn, window.rej_btn, window.keep_btn)) == counts
        assert record.decision.override is None and record.decision.is_kept is keep
        assert grid.card_delegate._thumbnail_image(record) == original_preview
        assert record.asset.path.read_bytes() == original_bytes


def test_act061_missing_asset_click_is_a_noop(qtbot, tmp_path):
    grid = _grid(qtbot, _record(tmp_path))
    inner = grid.card_delegate.image_rect(grid.visualRect(grid.model().index(0)))
    events = []
    for signal in (grid.keepRequested, grid.openRequested, grid.groupRequested,
                   grid.manualDecisionRequested, grid.issueRequested):
        signal.connect(lambda *args: events.append(args))
    grid.model().replace([])
    qtbot.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton,
                     pos=QPoint(inner.x() + 16, inner.y() + 16))
    assert not grid.selectedIndexes() and not grid._selected_asset_ids
    assert events == []


def test_act062_focused_card_paints_same_controls_as_hover_with_independent_ring(qtbot, tmp_path):
    grid = _grid(qtbot, _record(tmp_path))
    grid.clearFocus()
    grid._hover_row = None
    hovered, hover_circles, hover_labels = _render(grid, QStyle.StateFlag.State_MouseOver)
    focused, focus_circles, focus_labels = _render(grid, QStyle.StateFlag.State_HasFocus)
    assert focus_circles == hover_circles and len(focus_circles) == 1
    expected_labels = {"Bỏ", "⤢"}
    assert expected_labels <= {text for _, text in focus_labels}
    for rect, text in hover_labels:
        if text in expected_labels:
            assert focused.copy(rect.toRect()) == hovered.copy(rect.toRect())
    rect = grid.visualRect(grid.model().index(0))
    ring_region = QRect(rect.left() + 12, rect.top() + 7, rect.width() - 24, 3)
    focus_color = QColor("#55c5ff")
    assert any(focused.pixelColor(x, y) == focus_color
               for x in range(ring_region.left(), ring_region.right())
               for y in range(ring_region.top(), ring_region.bottom() + 1))
    assert grid.selectedIndexes() == []


def test_act062_tab_focus_reveals_actions_and_focusout_hides_them_without_hover(qtbot, tmp_path):
    host = QWidget()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    entry, after = QLineEdit(), QLineEdit()
    model = PhotoListModel()
    record = _record(tmp_path)
    model.replace([record])
    grid = PhotoGrid(model)
    for widget in (entry, grid, after):
        layout.addWidget(widget)
    QWidget.setTabOrder(entry, grid)
    QWidget.setTabOrder(grid, after)
    host.resize(620, 500)
    host.show()
    host.activateWindow()
    entry.setFocus()
    qtbot.waitUntil(entry.hasFocus)
    grid.selectionModel().setCurrentIndex(model.index(0), QItemSelectionModel.SelectionFlag.NoUpdate)
    grid._set_hover_position(None)
    inner = grid.card_delegate.image_rect(grid.visualRect(model.index(0)))
    action_pixel = QPoint(inner.x() + 12, inner.y() + 43)
    before = grid.viewport().grab().toImage().pixelColor(action_pixel)
    qtbot.keyClick(entry, Qt.Key.Key_Tab)
    qtbot.waitUntil(grid.hasFocus)
    assert grid._hover_row is None
    focused = grid.viewport().grab().toImage().pixelColor(action_pixel)
    assert focused == QColor("#a5534f") and focused != before
    assert record.decision.override is None
    qtbot.keyClick(grid, Qt.Key.Key_Tab)
    qtbot.waitUntil(after.hasFocus)
    assert grid.viewport().grab().toImage().pixelColor(action_pixel) == before


def test_act062_text_entry_keeps_focus_and_review_shortcuts_do_not_intercept(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(window)
    record = _record(tmp_path)
    window.model.replace([record])
    window.show()
    window.activateWindow()
    window.grid.setCurrentIndex(window.model.index(0))
    window.path_entry.setText("review")
    window.path_entry.setFocus()
    qtbot.waitUntil(window.path_entry.hasFocus)
    qtbot.keyClicks(window.path_entry, "gb")
    assert window.path_entry.text() == "reviewgb"
    qtbot.keyClick(window.path_entry, Qt.Key.Key_Left)
    qtbot.keyClick(window.path_entry, Qt.Key.Key_Delete)
    assert window.path_entry.text() == "reviewg"
    assert window.path_entry.hasFocus()
    assert record.decision.override is None
    assert window.model.rowCount() == 1 and record.asset.path.is_file()


@pytest.mark.parametrize("state", (QStyle.StateFlag.State_Selected, QStyle.StateFlag.State_HasFocus))
def test_act061_062_selection_and_focus_rings_preserve_thumbnail_pixels(qtbot, tmp_path, state):
    grid = _grid(qtbot, _record(tmp_path))
    grid.clearFocus()
    grid._hover_row = None
    plain, _, _ = _render(grid, QStyle.StateFlag.State_None)
    active, _, _ = _render(grid, state)
    center = grid.card_delegate.image_rect(grid.visualRect(grid.model().index(0))).center()
    interior = QRect(center.x() - 12, center.y() - 12, 24, 24)
    assert plain.copy(interior) == active.copy(interior), "A ring must not cover or dim the thumbnail"
