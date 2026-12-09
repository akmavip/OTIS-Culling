"""Original card pointer actions ACT055–058/060–063 on real Qt surfaces."""
from pathlib import Path
from PIL import Image
from PySide6.QtCore import Qt,QPoint,QRect
from PySide6.QtWidgets import QApplication,QStyleOptionViewItem,QStyle
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid,PhotoListModel
from otis_culling.app import MainWindow
from otis_culling.desktop.issue_presentation import measured_face_rectangles


def _record(root,*,keep=True,issue=False):
    path=root/"photo.jpg"
    Image.new("RGB",(140,120),(70,120,220)).save(path)
    asset=PhotoAsset("p",path,root,path.name)
    decision=PhotoDecision("p",auto_keep=keep)
    if issue:
        decision.issues.update({"EYES_CLOSED","DUPLICATE"})
    return PhotoAnalysis(asset,decision,status="OK")


def _rect(grid):
    rect=grid.visualRect(grid.model().index(0)).adjusted(3,3,-3,-3)
    return QRect(rect.x()+6,rect.y()+6,
                 rect.width()-12,min(grid.card_delegate.image_height,rect.height()-44))


def test_act055_056_pointer_hover_is_transient_without_photo_mutation(qtbot,tmp_path):
    rec=_record(tmp_path)
    original=rec.asset.path.read_bytes()
    model=PhotoListModel()
    model.replace([rec])
    grid=PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(500,480)
    grid.show()
    qtbot.wait(30)
    inside=_rect(grid).center()
    qtbot.mouseMove(grid.viewport(),inside)
    qtbot.wait(25)
    hovered=grid.indexAt(inside)
    assert hovered.isValid() and hovered.row()==0
    qtbot.mouseMove(grid.viewport(),QPoint(grid.viewport().width()-6,
                                          grid.viewport().height()-6))
    qtbot.wait(25)
    assert rec.decision.override is None
    assert rec.asset.path.read_bytes()==original


def test_act057_058_hover_action_toggles_keep_and_preserves_issue_tags(qtbot,tmp_path):
    win=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(win)
    rec=_record(tmp_path,issue=True)
    win.model.replace([rec])
    win.grid.resize(700,460)
    win.show()
    qtbot.wait(30)
    rect=_rect(win.grid)
    action=QPoint(rect.x()+40,rect.y()+48)
    before=rec.asset.path.read_bytes()
    qtbot.mouseClick(win.grid.viewport(),Qt.MouseButton.LeftButton,pos=action)
    assert rec.decision.is_kept is False
    assert rec.decision.issues=={"EYES_CLOSED","DUPLICATE"}
    qtbot.mouseClick(win.grid.viewport(),Qt.MouseButton.LeftButton,pos=action)
    assert rec.decision.is_kept is True
    assert rec.asset.path.read_bytes()==before
    win.close()


def test_act060_061_hover_expand_and_circle_are_independent(qtbot,tmp_path):
    rec=_record(tmp_path)
    model=PhotoListModel()
    model.replace([rec])
    grid=PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(500,460)
    grid.show()
    qtbot.wait(30)
    rect=_rect(grid)
    opens=[]
    grid.openRequested.connect(opens.append)
    qtbot.mouseClick(grid.viewport(),Qt.MouseButton.LeftButton,
                     pos=QPoint(rect.right()-16,rect.y()+16))
    assert opens==["p"]
    assert not grid.selectedIndexes()
    qtbot.mouseClick(grid.viewport(),Qt.MouseButton.LeftButton,
                     pos=QPoint(rect.x()+16,rect.y()+16))
    assert len(grid.selectedIndexes())==1
    assert rec.decision.is_kept


def test_act062_063_keyboard_focus_and_measured_issue_evidence(qtbot,tmp_path):
    rec=_record(tmp_path,issue=True)
    rec.face_regions=[(0.2,0.1,0.5,0.6)]
    model=PhotoListModel()
    model.replace([rec])
    grid=PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(480,440)
    grid.show()
    grid.setFocus()
    grid.setCurrentIndex(model.index(0))
    assert grid.currentIndex().isValid()
    assert rec.decision.override is None
    assert measured_face_rectangles(
        issues=rec.decision.issues,face_regions=rec.face_regions,
        bounds=(0,0,140,120)
    )==((28.0,12.0,70.0,72.0),)
