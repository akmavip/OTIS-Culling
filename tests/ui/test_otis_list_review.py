from io import BytesIO
import os
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase, QImage, QPainter
from PySide6.QtWidgets import QStyle, QStyleOptionViewItem

from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid, PhotoListModel


class TextPainter(QPainter):
    def __init__(self, canvas):
        super().__init__(canvas)
        self.runs = {}

    def drawText(self, rectangle, flags, text):
        self.runs[text] = rectangle
        return super().drawText(rectangle, flags, text)


@pytest.fixture
def system_font(qapp):
    if QFontDatabase.families():
        yield
        return
    # On Windows, Qt's offscreen platform doesn't enumerate the system fonts.
    font = Path(os.environ.get("SystemRoot", "")) / "Fonts" / "segoeui.ttf"
    assert font.is_file(), "The rendering test requires an installed UI font"
    font_id = QFontDatabase.addApplicationFont(str(font))
    assert font_id >= 0
    try:
        yield
    finally:
        QFontDatabase.removeApplicationFont(font_id)


def list_view(qtbot, tmp_path, width):
    with BytesIO() as data:
        Image.new("RGB", (16, 24), "#e72d56").save(data, format="PNG")
        png = data.getvalue()
    model = PhotoListModel()
    for name in ("01", "02"):
        asset = PhotoAsset(name, tmp_path / (name + ".jpg"), tmp_path, name + ".jpg")
        choice = PhotoDecision(name, group_id="G3", machine_rank=2, issues={"DUPLICATE"})
        model.append(PhotoAnalysis(asset, choice, thumbnail_png=png, status="OK"))
    grid = PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(width, 380)
    grid.set_display_mode("LIST")
    grid.show()
    qtbot.waitUntil(lambda: grid.visualRect(model.index(1, 0)).isValid())
    return grid


@pytest.mark.parametrize("width", [510, 920])
def test_list_thumbnail_filename_evidence_decision_and_selection_columns(qtbot, tmp_path, system_font, width):
    grid = list_view(qtbot, tmp_path, width)
    index = grid.model().index(0, 0)
    rect = grid.visualRect(index)
    assert rect.width() > width - 55
    assert grid.horizontalScrollBar().maximum() == 0
    columns = grid.card_delegate.list_columns(rect)
    assert columns["thumbnail"].width() == 42 and columns["thumbnail"].height() == 52
    assert columns["filename"].left() > columns["thumbnail"].right()
    assert columns["badges"].left() > columns["filename"].right()
    assert columns["decision"].left() > columns["badges"].right()
    assert columns["select"].left() > columns["decision"].right()

    option = QStyleOptionViewItem()
    option.rect = rect
    option.state = QStyle.StateFlag.State_Enabled
    grid._hover_row = None
    image = QImage(grid.viewport().size(), QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.black)
    painter = TextPainter(image)
    try:
        grid.card_delegate.paint(painter, option, index)
    finally:
        painter.end()
    assert image.pixelColor(columns["thumbnail"].center()).name() == "#e72d56"
    assert {"01.jpg", "Nhóm G3 · hạng #2", "Trùng", "Giữ lại"} <= painter.runs.keys()
    assert any(text.startswith("Máy chọn") for text in painter.runs)
    assert rect.contains(painter.runs["01.jpg"]) and rect.contains(painter.runs["Trùng"])


@pytest.mark.parametrize("mode", ["GRID", "LIST"])
@pytest.mark.parametrize("manual, label", [(None, "Cần duyệt"), (True, "Bạn đã giữ")])
def test_warning_and_manual_tags_paint_with_the_original_evidence(qtbot, tmp_path, system_font, mode, manual, label):
    grid = list_view(qtbot, tmp_path, 900)
    model = grid.model()
    index = model.index(0, 0)
    record = model.get(index)
    record.workflow_version = 3
    record.decision.issues = {"EYE_UNCERTAIN"}
    record.decision.override = manual
    model.upsert(record)
    grid.set_display_mode(mode)
    option = QStyleOptionViewItem()
    option.rect = grid.visualRect(index)
    option.state = QStyle.StateFlag.State_Enabled
    grid._hover_row = None
    image = QImage(grid.viewport().size(), QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.black)
    painter = TextPainter(image)
    try:
        grid.card_delegate.paint(painter, option, index)
    finally:
        painter.end()
    assert label in painter.runs and "Mắt chưa rõ" not in painter.runs
    assert not any(text.startswith("Máy chọn") for text in painter.runs)
    assert (manual is not None or "Giữ lại" not in painter.runs)


def test_list_actions_use_the_same_row_and_do_not_change_other_selections(qtbot, tmp_path):
    grid = list_view(qtbot, tmp_path, 850)
    index = grid.model().index(1, 0)
    row = grid.visualRect(index)
    actions = grid.card_delegate.card_action_rects(row)
    badge = grid.card_delegate.badge_layout(row, {"DUPLICATE"})[0][2]
    emitted = []
    grid.openRequested.connect(lambda asset_id: emitted.append(("open", asset_id)))
    grid.keepRequested.connect(lambda asset_id: emitted.append(("keep", asset_id)))
    grid.groupRequested.connect(lambda group: emitted.append(("group", group)))
    grid.issueRequested.connect(lambda asset_id, code: emitted.append((asset_id, code)))

    for rect in (actions["select"], actions["expand"], actions["group"], actions["keep"], badge):
        qtbot.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert emitted == [("open", "02"), ("group", "G3"), ("keep", "02"), ("02", "DUPLICATE")]
    assert grid.selectedIndexes() == [index]
    grid.set_display_mode("GRID")
    assert grid.selectedIndexes() == [index]
