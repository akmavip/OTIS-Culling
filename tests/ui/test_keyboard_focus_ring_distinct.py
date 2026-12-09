"""CM18: independent keyboard focus ring must not be mistaken for selection."""
from pathlib import Path

from PySide6.QtCore import QRect
from PySide6.QtGui import QImage,QPainter,QColor
from PySide6.QtWidgets import QStyle,QStyleOptionViewItem

from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid,PhotoListModel


def _render(grid,state):
    canvas=QImage(194,231,QImage.Format.Format_ARGB32)
    canvas.fill(QColor("#060606"))
    option=QStyleOptionViewItem()
    option.rect=QRect(0,0,194,231)
    option.state=state
    painter=QPainter(canvas)
    try:
        grid.card_delegate.paint(painter,option,grid.model().index(0))
    finally:
        painter.end()
    return canvas


def _has_color(canvas,target):
    color=QColor(target)
    for y in range(4,14):
        for x in range(10,180):
            pixel=canvas.pixelColor(x,y)
            if max(abs(pixel.red()-color.red()),
                   abs(pixel.green()-color.green()),
                   abs(pixel.blue()-color.blue()))<10:
                return True
    return False


def test_focus_is_cyan_and_selection_is_separate_gold(qtbot):
    model=PhotoListModel()
    model.replace([PhotoAnalysis(
        PhotoAsset("p",Path("p.jpg"),Path("."),"p.jpg"),
        PhotoDecision("p"),status="OK"
    )])
    grid=PhotoGrid(model)
    qtbot.addWidget(grid)
    focused=_render(grid,QStyle.StateFlag.State_HasFocus)
    selected=_render(grid,QStyle.StateFlag.State_Selected)
    assert _has_color(focused,"#55C5FF"), "Focus ring must be visibly distinct"
    assert _has_color(selected,"#f0d79d"), "Selected state has its own ring"
    assert not _has_color(selected,"#55C5FF")
