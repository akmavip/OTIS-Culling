"""Coalesced rendering, independent of the frequency of worker events."""
from pathlib import Path

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.live_lanes import LiveLanePanel
from otis_culling.engine import PhotoAnalysis
from otis_culling.workflows.events import RunPhase


def photo(name):
    path = Path(name + ".jpg")
    return PhotoAnalysis(PhotoAsset(name, path, path.parent, path.name),
                         PhotoDecision(name, issues={"BLUR"}), status="OK")


def test_deferred_lane_batches_and_never_requests_incoming_thumbnail(qtbot):
    panel = LiveLanePanel(deferred=True)
    qtbot.addWidget(panel)
    panel.start("one", 1)
    requests = []
    panel.thumbnailRequested.connect(lambda *args: requests.append(args))
    for name in ("a", "b", "c"):
        assert panel.push(photo(name), run_id="one", generation=1)
    assert panel.lane_counts()["ANY"] == 3
    assert panel.visible_asset_ids() == ()
    assert requests == []
    panel.flush()
    assert panel.visible_asset_ids() == ("a", "b", "c")
    assert (panel.preview_label.width(), panel.preview_label.height()) == (160, 120)
    assert requests == []
    panel.start("two", 2)
    assert not panel.push(photo("old"), run_id="one", generation=1)
    panel.flush()
    assert panel.visible_asset_ids() == ()


def test_v5_progress_two_second_and_statistics_five_second_cadence(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "state", workflow_version=3)
    qtbot.addWidget(window)
    try:
        clock = [0.]
        window._live_clock = lambda: clock[0]
        window._reset_live_render()
        panel = window.live_lanes
        panel.start("run", window._live_generation)
        window.live_progress.phase(RunPhase.ANALYZING, total=10)
        window._analysis_progress(1, 10)
        panel.push(photo("a"), run_id="run", generation=window._live_generation)
        clock[0] = 1
        window._render_live_updates()
        assert panel.stage_values["analyze"].text() != "1 / 10"
        assert panel.visible_asset_ids() == ()
        clock[0] = 2
        window._render_live_updates()
        assert panel.stage_values["analyze"].text() == "1 / 10"
        assert panel.visible_asset_ids() == ()
        window._analysis_progress(4, 10)
        clock[0] = 3
        window._render_live_updates()
        assert panel.stage_values["analyze"].text() == "1 / 10"
        clock[0] = 4
        window._render_live_updates()
        assert panel.stage_values["analyze"].text() == "4 / 10"
        assert panel.visible_asset_ids() == ()
        clock[0] = 5
        window._render_live_updates()
        assert panel.visible_asset_ids() == ("a",)
        window._analysis_progress(10, 10)
        window._grouping_progress(1, 2)
        clock[0] = 5.1
        window._render_live_updates(force=True)
        assert panel.stage_values["analyze"].text() == "10 / 10"
        assert window.progress_bar.value() == window.live_progress.percent
    finally:
        window.close()


def test_deferred_lane_rejects_late_thumbnail_for_evicted_row(qtbot):
    panel = LiveLanePanel(deferred=True, max_recent_records=16)
    qtbot.addWidget(panel)
    panel.start("one", 1)
    panel.push(photo("old"), run_id="one", generation=1)
    panel.flush()
    assert panel.hover_photo("old")
    for i in range(16):
        panel.push(photo(str(i)), run_id="one", generation=1)
    assert not panel.accept_thumbnail("old", b"not-png", run_id="one", generation=1)
    assert not panel.hover_photo("old")
    assert not panel.open_photo("old")
    panel.flush()
    assert panel.visible_asset_ids() == tuple(str(i) for i in range(16))
