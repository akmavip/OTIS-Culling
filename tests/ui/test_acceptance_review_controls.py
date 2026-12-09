"""CM19 real Qt action evidence for thumb size, view modes and undo/redo."""
from pathlib import Path
from PySide6.QtCore import Qt
from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis


def test_act016_017_018_019_thumbnail_slider_and_view_buttons(qtbot,tmp_path):
    w=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(w)
    source=tmp_path/"pic.jpg"
    source.write_bytes(b"fixture")
    asset=PhotoAsset("picture",source,tmp_path,source.name)
    w.model.replace([PhotoAnalysis(asset,PhotoDecision("picture"),status="OK")])
    qtbot.mouseClick(w.view_large_btn,Qt.MouseButton.LeftButton)
    assert w.grid.display_mode=="LARGE"
    qtbot.mouseClick(w.view_list_btn,Qt.MouseButton.LeftButton)
    assert w.grid.display_mode=="LIST"
    qtbot.mouseClick(w.view_grid_btn,Qt.MouseButton.LeftButton)
    assert w.grid.display_mode=="GRID"
    w.thumb_slider.setValue(269)
    assert w.grid.card_delegate.card_width==269
    assert w.model.rowCount()==1


def test_act030_031_real_review_undo_redo_buttons(qtbot,tmp_path):
    w=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(w)
    source=tmp_path/"test.jpg"
    source.write_bytes(b"valuable photo")
    item=PhotoAnalysis(PhotoAsset("a",source,tmp_path,source.name),
                       PhotoDecision("a",auto_keep=True),status="OK")
    w.model.replace([item])
    w.toggle_keep("a")
    assert not w.model.find("a").decision.is_kept
    qtbot.mouseClick(w.undo_button,Qt.MouseButton.LeftButton)
    assert w.model.find("a").decision.is_kept
    qtbot.mouseClick(w.redo_button,Qt.MouseButton.LeftButton)
    assert not w.model.find("a").decision.is_kept
    assert source.read_bytes()==b"valuable photo"
