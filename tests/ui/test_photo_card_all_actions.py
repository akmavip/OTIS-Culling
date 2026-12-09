"""CM11 basic real Qt controls, no decorative-only view toggles."""
from pathlib import Path
from PySide6.QtCore import Qt
from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis


def test_view_controls_are_connected_to_grid(qtbot,tmp_path):
    window=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(window)
    qtbot.mouseClick(window.view_list_btn,Qt.MouseButton.LeftButton)
    assert window.grid.display_mode=="LIST"
    qtbot.mouseClick(window.view_large_btn,Qt.MouseButton.LeftButton)
    assert window.grid.display_mode=="LARGE"
    qtbot.mouseClick(window.view_grid_btn,Qt.MouseButton.LeftButton)
    assert window.grid.display_mode=="GRID"


def test_status_filters_do_not_change_manual_decision(qtbot,tmp_path):
    window=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(window)
    asset=PhotoAsset("one",tmp_path/"one.jpg",tmp_path,"one.jpg")
    rec=PhotoAnalysis(asset,PhotoDecision("one",auto_keep=False),status="OK")
    rec.decision.issues.add("DUPLICATE")
    window.model.replace([rec])
    window.set_filter("REJECT")
    assert window.model.rowCount()==1
    window.set_issue_filter("DUPLICATE")
    assert window.model.rowCount()==1
    window.set_filter("KEEP")
    assert window.model.rowCount()==0
    assert rec.decision.is_kept is False
