"""Qt regression for visible, fully clickable issue badges on compact cards."""
from pathlib import Path
import os

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFontDatabase, QHelpEvent, QImage, QPainter
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionViewItem, QToolTip

from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.issue_presentation import issue_badges
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid, PhotoListModel


ISSUES = {
    "DUPLICATE", "BLUR", "BLUR_SUSPECTED_GLOBAL", "EYES_CLOSED", "HEAD_DOWN_EYE",
    "TILT_WARNING", "DARK_IMAGE", "UNREADABLE", "RAW_UNSUPPORTED",
}
# BLUR_SUSPECTED_GLOBAL is merged into BLUR and TILT_WARNING is hidden on cards.
SHOWN = ISSUES - {"BLUR_SUSPECTED_GLOBAL", "TILT_WARNING"}


@pytest.fixture
def windows_badge_font(qapp):
    if QFontDatabase.families():
        yield
        return
    # The Qt offscreen platform may not register installed Windows fonts.
    font = Path(os.environ.get("SystemRoot", "")) / "Fonts" / "segoeui.ttf"
    if not font.is_file():
        pytest.skip("No fonts available in this Qt renderer")
    font_id = QFontDatabase.addApplicationFont(str(font))
    assert font_id >= 0
    try:
        yield
    finally:
        QFontDatabase.removeApplicationFont(font_id)


class RecordingPainter(QPainter):
    def __init__(self, image):
        super().__init__(image)
        self.text_runs = []

    def drawText(self, rect, *args):
        text = args[-1]
        self.text_runs.append((self.pen().color().name(), rect, text,
                               self.fontMetrics().horizontalAdvance(text)))
        return super().drawText(rect, *args)


@pytest.mark.parametrize("mode", ["minimum", "default", "list"])
def test_every_issue_badge_on_small_cards_is_readable_and_clickable(
        qtbot, tmp_path, windows_badge_font, mode):
    photo = tmp_path / "portrait.jpg"
    record = PhotoAnalysis(PhotoAsset("photo", photo, tmp_path, photo.name),
                           PhotoDecision("photo", issues=ISSUES.copy(),
                                         group_id="group", machine_rank=1), status="OK")
    model = PhotoListModel()
    model.replace([record])
    grid = PhotoGrid(model)
    qtbot.addWidget(grid)
    if mode == "minimum":
        grid.set_thumbnail_size(130)
    if mode == "list":
        grid.set_display_mode("LIST")
    grid.resize(780, 430)
    grid.show()
    index = model.index(0, 0)
    qtbot.waitUntil(lambda: grid.visualRect(index).isValid())

    option = QStyleOptionViewItem()
    option.rect = grid.visualRect(index)
    option.state = QStyle.StateFlag.State_MouseOver
    grid._hover_row = 0
    canvas = QImage(grid.viewport().size(), QImage.Format.Format_ARGB32)
    canvas.fill(Qt.GlobalColor.black)
    painter = RecordingPainter(canvas)
    try:
        grid.card_delegate.paint(painter, option, index)
    finally:
        painter.end()

    descriptions = {badge.color.lower(): badge for badge in issue_badges(SHOWN)}
    runs = [(descriptions[color], rect, label, width)
            for color, rect, label, width in painter.text_runs if color in descriptions]
    assert {badge.code for badge, *_ in runs} == SHOWN
    card = option.rect
    caption, = [rect for _, rect, text, _ in painter.text_runs if text == photo.name]
    for badge, rect, label, width in runs:
        assert rect.top() >= card.top() + 9, (badge.code, rect)
        assert rect.left() >= card.left() + 9 and rect.right() <= card.right() - 9
        if mode == "list":
            assert rect.left() > caption.right(), (badge.code, rect, caption)
        else:
            assert rect.bottom() < caption.top(), (badge.code, rect, caption)
        assert width <= rect.width(), (badge.code, label, width, rect.width())

    global_badge, global_rect, global_label, _ = next(
        run for run in runs if run[0].code == "BLUR")
    if mode == "minimum":
        assert global_label == "Mờ/rung"
    point = global_rect.center()
    help_event = QHelpEvent(QEvent.Type.ToolTip, point, grid.viewport().mapToGlobal(point))
    QApplication.sendEvent(grid.viewport(), help_event)
    assert not QToolTip.isVisible()
    QToolTip.hideText()

    emitted = []
    grid.issueRequested.connect(lambda asset, issue: emitted.append((asset, issue)))
    for _, rect, _, _ in runs:
        qtbot.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert emitted == [("photo", badge.code) for badge, *_ in runs]
    assert record.decision.override is None
    assert model.data(index, Qt.ItemDataRole.ToolTipRole) is None
    accessible = model.data(index, Qt.ItemDataRole.AccessibleDescriptionRole)
    assert all(badge.label in accessible for badge in descriptions.values())
