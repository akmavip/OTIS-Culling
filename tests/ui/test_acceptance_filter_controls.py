"""Execute the original ACT009–015 with actual Qt buttons, not handler-name stubs."""
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis


def _record(root, name, *, keep, issues=()):
    path=root/name
    asset=PhotoAsset(name,path,root,name)
    rec=PhotoAnalysis(asset,PhotoDecision(name,auto_keep=keep),status="OK")
    rec.decision.issues.update(issues)
    return rec


def _click(qtbot,window,label):
    buttons=[x for x in window.findChildren(QPushButton)
             if x.text()==label and not window.live_lanes.isAncestorOf(x)]
    assert len(buttons)==1, f"Missing or ambiguous wired control: {label}"
    assert buttons[0].accessibleName() == label
    qtbot.mouseClick(buttons[0],Qt.MouseButton.LeftButton)


def test_act009_010_011_status_filter_buttons(qtbot,tmp_path):
    w=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(w)
    w.model.replace([
        _record(tmp_path,"keep.jpg",keep=True),
        _record(tmp_path,"reject.jpg",keep=False,issues=["DUPLICATE"]),
    ])
    w._refresh_counters()
    _click(qtbot,w,"Lỗi 1")
    assert [x.asset.path.name for x in (w.model.get(w.model.index(i)) for i in range(w.model.rowCount()))]==["reject.jpg"]
    _click(qtbot,w,"Đạt 1")
    assert [w.model.get(w.model.index(i)).asset.path.name for i in range(w.model.rowCount())]==["keep.jpg"]
    _click(qtbot,w,"Tất cả 2")
    assert w.model.rowCount()==2


def test_act012_013_014_015_issue_lane_buttons(qtbot,tmp_path):
    w=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(w)
    w.model.replace([
        _record(tmp_path,"blur.jpg",keep=False,issues=["BLUR"]),
        _record(tmp_path,"closed.jpg",keep=False,issues=["EYES_CLOSED"]),
        _record(tmp_path,"dup.jpg",keep=False,issues=["DUPLICATE"]),
    ])
    w._refresh_counters()
    for text,code in [("Mờ / rung","BLUR"),("Mắt","EYES_CLOSED"),("Trùng / cùng khoảnh khắc","DUPLICATE")]:
        _click(qtbot,w,text + " 1")
        assert w.live_progress.selected_lane==code
        assert w.model.rowCount()==1
    _click(qtbot,w,"Mọi ảnh 3")
    assert w.model.rowCount()==3
