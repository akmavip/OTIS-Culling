"""ACT055–056: verify Qt hover rendering without desktop foreground dependency."""
from pathlib import Path
from PIL import Image
from PySide6.QtCore import QPoint,QPointF,QRect,QEvent,Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid,PhotoListModel


def _move(widget,point):
    event=QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(point),
        QPointF(widget.mapToGlobal(point)),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(widget,event)
    QApplication.processEvents()


def test_act055_056_hover_button_pixel_appears_and_disappears(qtbot,tmp_path):
    image=tmp_path/"one.jpg"
    Image.new("RGB",(140,120),(70,120,220)).save(image)
    asset=PhotoAsset("one",image,tmp_path,image.name)
    record=PhotoAnalysis(asset,PhotoDecision("one"),status="OK")
    model=PhotoListModel()
    model.replace([record])
    grid=PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(600,460)
    # Isolate pointer hover; a keyboard-focused card deliberately keeps actions visible.
    grid.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    grid.show()
    qtbot.wait(50)
    assert not grid.hasFocus()
    rect=grid.visualRect(model.index(0)).adjusted(3,3,-3,-3)
    inner=QRect(rect.x()+6,rect.y()+6,
                rect.width()-12,min(grid.card_delegate.image_height,rect.height()-44))
    center=QPoint(inner.x()+36,inner.y()+48)
    outside=QPoint(grid.viewport().width()-5,grid.viewport().height()-5)
    _move(grid.viewport(),outside)
    before=grid.viewport().grab().toImage().pixelColor(center).getRgb()
    _move(grid.viewport(),center)
    hovered=grid.viewport().grab().toImage().pixelColor(center).getRgb()
    assert grid._hover_row == 0
    _move(grid.viewport(),outside)
    after=grid.viewport().grab().toImage().pixelColor(center).getRgb()
    assert hovered!=before, f"No real hover paint transition: {before} vs {hovered}"
    assert after==before, f"Leave must restore original card: {after} vs {before}"
    assert record.decision.override is None
    assert image.exists()
