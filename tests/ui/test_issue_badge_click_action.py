"""ACT063 real issue badge opens detail evidence without fabricating ROI."""
from pathlib import Path
from PIL import Image
from PySide6.QtCore import Qt,QPoint,QRect
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid,PhotoListModel
from otis_culling.app import MainWindow
from otis_culling.desktop.detail_dialog import PhotoDetailDialog


def _record(root):
    path=root/"portrait.jpg"
    Image.new("RGB",(140,120),(100,70,150)).save(path)
    rec=PhotoAnalysis(
        PhotoAsset("p",path,root,path.name),
        PhotoDecision("p",issues={"DUPLICATE","EYES_CLOSED"}),status="OK"
    )
    rec.face_regions=[(0.2,0.3,0.4,0.5)]
    return rec


def _badge_point(grid,pos):
    index = grid.model().index(0, 0)
    record = grid.model().get(index)
    badge = grid.card_delegate.badge_layout(grid.visualRect(index), record.decision.issues)[pos]
    return badge[2].center()


def test_issue_badge_click_emits_exact_issue_not_decision(qtbot,tmp_path):
    rec=_record(tmp_path)
    model=PhotoListModel()
    model.replace([rec])
    grid=PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(500,460)
    grid.show()
    qtbot.wait(50)
    opened=[]
    grid.issueRequested.connect(lambda asset,issue:opened.append((asset,issue)))
    qtbot.mouseClick(grid.viewport(),Qt.MouseButton.LeftButton,
                     pos=_badge_point(grid,0))
    qtbot.mouseClick(grid.viewport(),Qt.MouseButton.LeftButton,
                     pos=_badge_point(grid,1))
    assert opened==[("p","DUPLICATE"),("p","EYES_CLOSED")]
    assert rec.decision.override is None


def test_issue_detail_highlights_grounded_roi_or_only_reason(qtbot,monkeypatch,tmp_path):
    rec=_record(tmp_path)
    rec.face_evidence = {"face_observations": [{
        "validity": "VALID",
        "eye_regions": {"left": (0.27, 0.40, 0.06, 0.03)},
    }]}
    win=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(win)
    win.model.replace([rec])
    win.resize(1440,900)
    win.show()
    qtbot.wait(50)
    observed=[]
    def fake_exec(dialog):
        observed.append((dialog.focus_issue, dialog.evidence_selector.currentText(),
                         dialog.evidence_image.pixmap().isNull()))
        return 0
    monkeypatch.setattr(PhotoDetailDialog,"exec",fake_exec)
    qtbot.mouseClick(win.grid.viewport(),Qt.MouseButton.LeftButton,
                     pos=_badge_point(win.grid,1))
    qtbot.mouseClick(win.grid.viewport(),Qt.MouseButton.LeftButton,
                     pos=_badge_point(win.grid,0))
    assert observed[0] == ("EYES_CLOSED", "Mắt trái · Khuôn mặt 1", False)
    assert observed[1] == ("DUPLICATE", "", True)
    assert rec.decision.override is None
    win.close()
