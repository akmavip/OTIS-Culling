"""CM11: card hover controls operate, source filename tooltip alongside the caption."""
from pathlib import Path

from PySide6.QtCore import Qt,QPoint,QRect,QEvent
from PySide6.QtGui import QHelpEvent
from PySide6.QtWidgets import QApplication,QToolTip
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid,PhotoListModel,PhotoCardDelegate


def _record(root,name,*,group=None,keep=True):
    photo=PhotoAsset(name,root/(name+".jpg"),root,name+".jpg")
    decision=PhotoDecision(name,auto_keep=keep,group_id=group,
                           machine_rank=1 if group else None)
    return PhotoAnalysis(photo,decision,status="OK")


def _setup(qtbot,tmp_path,record):
    model=PhotoListModel()
    model.replace([record])
    grid=PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(600,420)
    grid.show()
    qtbot.wait(20)
    rect=grid.visualRect(model.index(0,0)).adjusted(3,3,-3,-3)
    inner=QRect(rect.x()+6,rect.y()+6,
                rect.width()-12,min(grid.card_delegate.image_height,rect.height()-44))
    return model,grid,inner


def test_filename_stays_in_caption_and_hover_is_quiet(qtbot, tmp_path):
    record = _record(tmp_path, "ảnh lễ cưới")
    model, grid, inner = _setup(qtbot, tmp_path, record)
    assert model.index(0, 0).data(Qt.ItemDataRole.DisplayRole) == record.asset.path.name
    point = inner.center()
    help_event = QHelpEvent(QEvent.Type.ToolTip, point, grid.viewport().mapToGlobal(point))
    try:
        QApplication.sendEvent(grid.viewport(), help_event)
        assert not QToolTip.isVisible()
        assert model.index(0, 0).data(Qt.ItemDataRole.ToolTipRole) is None
        assert record.decision.override is None
    finally:
        QToolTip.hideText()


def test_hover_circle_toggles_selection_without_changing_keep(qtbot,tmp_path):
    record=_record(tmp_path,"a")
    model,grid,inner=_setup(qtbot,tmp_path,record)
    # ACT061: selection circle is independent at the top-left.
    point=QPoint(inner.x()+16,inner.y()+16)
    qtbot.mouseClick(grid.viewport(),Qt.MouseButton.LeftButton,pos=point)
    assert len(grid.selectedIndexes())==1
    assert record.decision.is_kept
    qtbot.mouseClick(grid.viewport(),Qt.MouseButton.LeftButton,pos=point)
    assert len(grid.selectedIndexes())==0
    assert record.decision.is_kept


def test_click_group_tag_opens_group_review(qtbot,tmp_path):
    record=_record(tmp_path,"a",group="g1")
    model,grid,inner=_setup(qtbot,tmp_path,record)
    selected=[]
    grid.groupRequested.connect(selected.append)
    point=grid.card_delegate.status_rect(grid.visualRect(model.index(0,0)), "Máy chọn #1").center()
    qtbot.mouseClick(grid.viewport(),Qt.MouseButton.LeftButton,pos=point)
    assert selected==["g1"]


def test_hover_keep_action_is_clickable_without_selecting_card(qtbot,tmp_path):
    record=_record(tmp_path,"a")
    model,grid,inner=_setup(qtbot,tmp_path,record)
    seen=[]
    grid.keepRequested.connect(seen.append)
    point=QPoint(inner.x()+40,inner.y()+50)
    qtbot.mouseClick(grid.viewport(),Qt.MouseButton.LeftButton,pos=point)
    assert seen==["a"]
    assert not grid.selectedIndexes()
