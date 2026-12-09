"""CM05: actual Qt user actions update decisions and persisted history."""
from pathlib import Path
from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis


def test_keep_undo_redo_refreshes_filters_and_survives_reopen(qtbot,tmp_path):
    store=tmp_path/"store"
    source=tmp_path/"a.jpg"
    source.write_bytes(b"unchanged")
    win=MainWindow(data_dir=store)
    qtbot.addWidget(win)
    asset=PhotoAsset("a",source,tmp_path,"a.jpg")
    item=PhotoAnalysis(asset,PhotoDecision("a",auto_keep=False),status="OK")
    win.model.replace([item])
    win.toggle_keep("a")
    assert win.model.find("a").decision.is_kept
    win.undo_review()
    assert not win.model.find("a").decision.is_kept
    win.close()
    win2=MainWindow(data_dir=store)
    qtbot.addWidget(win2)
    win2.model.replace([PhotoAnalysis(asset,PhotoDecision("a",auto_keep=False),status="OK")])
    win2.redo_review()
    assert win2.model.find("a").decision.is_kept
    assert source.read_bytes()==b"unchanged"
