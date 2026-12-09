"""CM12 actual MainWindow Live Lanes integration, not standalone widget only."""
from pathlib import Path

from PIL import Image
from PySide6.QtCore import Qt
from otis_culling.app import MainWindow
from otis_culling.desktop.live_lanes import LiveLanePanel


def test_main_window_shows_live_lanes_while_analyzing_and_updates_cards(qtbot,tmp_path):
    root=tmp_path/"source"
    root.mkdir()
    Image.new("RGB",(170,110),(150,75,30)).save(root/"a.jpg")
    Image.new("RGB",(170,110),(15,180,190)).save(root/"b.jpg")
    w=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(w)
    assert isinstance(w.live_lanes,LiveLanePanel)
    w.set_source_folder(root)
    qtbot.waitUntil(lambda:w.preview_complete,timeout=15000)
    w.start_analysis()
    qtbot.waitUntil(lambda:w.analysis_finished,timeout=30000)
    assert len(w.model.analyses)==2
    assert set(w.live_lanes.visible_asset_ids())=={
        r.asset.asset_id for r in w.model.analyses
    }
    qtbot.mouseClick(w.live_lanes.lane_buttons["BLUR"],Qt.MouseButton.LeftButton)
    assert w.live_progress.selected_lane=="BLUR"
    assert w.model.issue_filter=="BLUR"
    w.close()


def test_live_lane_opens_photo_hidden_by_results_tab(qtbot, monkeypatch, tmp_path):
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.desktop.detail_dialog import PhotoDetailDialog
    from otis_culling.engine import PhotoAnalysis

    photo = tmp_path / "blur.jpg"
    Image.new("RGB", (10, 10)).save(photo)
    item = PhotoAnalysis(
        PhotoAsset("blur", photo, tmp_path, photo.name),
        PhotoDecision("blur", auto_keep=False, issues={"BLUR"}),
    )
    window = MainWindow(data_dir=tmp_path / "data")
    qtbot.addWidget(window)
    window.model.replace([item])
    window.set_filter("KEEP")
    assert window.model.rowCount() == 0
    window.live_lanes.start("fixture-run", 1)
    window.live_lanes.push(item, run_id="fixture-run", generation=1)
    opened = []
    monkeypatch.setattr(PhotoDetailDialog, "exec", lambda dialog: opened.append(dialog.active_asset_id))

    assert window.live_lanes.open_photo("blur")
    assert opened == ["blur"]
