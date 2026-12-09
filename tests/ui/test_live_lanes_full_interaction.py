"""CM12 ACT067-070: live issue lanes and bounded interactive previews."""
from pathlib import Path
from PySide6.QtCore import Qt
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.live_lanes import LiveLanePanel


def _rec(index,issues=(),group=None):
    path=Path(f"photo{index}.jpg")
    decision=PhotoDecision(str(index),issues=set(issues),group_id=group)
    return PhotoAnalysis(PhotoAsset(str(index),path,Path("."),path.name),
                         decision,status="OK")


def test_act067_click_issue_lane_updates_live_preview_without_pausing_worker(qtbot):
    panel=LiveLanePanel()
    qtbot.addWidget(panel)
    panel.start("runA",3)
    assert panel.push(_rec(1,("BLUR",)),run_id="runA",generation=3)
    assert panel.push(_rec(2,("EYES_CLOSED",)),run_id="runA",generation=3)
    assert panel.push(_rec(3,("DUPLICATE",)),run_id="runA",generation=3)
    selected=[]
    panel.laneSelected.connect(selected.append)
    qtbot.mouseClick(panel.lane_buttons["BLUR"],Qt.MouseButton.LeftButton)
    assert selected==["BLUR"]
    assert panel.selected_lane=="BLUR"
    assert panel.visible_asset_ids()==("1",)
    assert panel.push(_rec(4,("BLUR",)),run_id="runA",generation=3)
    assert panel.visible_asset_ids()==("1","4")
    # Queued results from a switched source must not leak into new run.
    panel.start("runB",4)
    assert not panel.push(_rec(5,("BLUR",)),run_id="runA",generation=3)
    assert panel.visible_asset_ids()==()


def test_act068_069_thumbnail_hover_and_full_view_requests_are_signal_only(qtbot):
    panel=LiveLanePanel()
    qtbot.addWidget(panel)
    panel.start("runA",1)
    panel.push(_rec(1,("DUPLICATE",)),run_id="runA",generation=1)
    requested=[]
    opened=[]
    panel.thumbnailRequested.connect(lambda asset,size:requested.append((asset,size)))
    panel.openRequested.connect(opened.append)
    assert panel.hover_photo("1")
    assert requested==[("1",512)]
    assert panel.open_photo("1")
    assert opened==["1"]
    assert not panel.open_photo("unknown")
    assert not panel.hover_photo("unknown")


def test_act070_group_overflow_expands_only_on_user_command(qtbot):
    panel=LiveLanePanel(max_visible_group=3)
    qtbot.addWidget(panel)
    panel.start("session",7)
    for i in range(8):
        panel.push(_rec(i,("DUPLICATE",),group="group1"),
                   run_id="session",generation=7)
    qtbot.mouseClick(panel.lane_buttons["DUPLICATE"],Qt.MouseButton.LeftButton)
    assert len(panel.visible_asset_ids())==3
    assert panel.overflow_button.isVisibleTo(panel) or panel.overflow_button.isEnabled()
    assert "+5" in panel.overflow_button.text()
    seen=[]
    panel.groupExpanded.connect(seen.append)
    qtbot.mouseClick(panel.overflow_button,Qt.MouseButton.LeftButton)
    assert seen==["group1"]
    assert len(panel.visible_asset_ids())==8
    assert not panel.overflow_button.isEnabled()


def test_scoring_update_preserves_selected_asset_and_scroll(qtbot):
    panel = LiveLanePanel()
    qtbot.addWidget(panel)
    panel.resize(520, 380)
    panel.show()
    panel.start("session", 1)
    records = [_rec(i, ("BLUR",)) for i in range(80)]
    panel.load_results(records, run_id="session", generation=1)
    panel.select_lane("BLUR")
    panel.photo_list.setCurrentRow(40)
    scroll = panel.photo_list.verticalScrollBar()
    qtbot.waitUntil(lambda: scroll.maximum() > 10)
    scroll.setValue(scroll.maximum() // 2)
    previous_scroll = scroll.value()

    assert panel.push(_rec(81, ("BLUR",)), run_id="session", generation=1)
    current = panel.photo_list.currentItem()
    assert current is not None
    assert current.isSelected()
    assert current.data(Qt.ItemDataRole.UserRole) == "40"
    assert scroll.value() == previous_scroll

    panel.start("another session", 2)
    assert panel.photo_list.currentItem() is None
    assert panel.visible_asset_ids() == ()
