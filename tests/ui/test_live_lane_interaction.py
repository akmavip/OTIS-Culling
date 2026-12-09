"""CM12: live progress lanes keep partial fraction and user interactions."""
from otis_culling.desktop.progress_page import LiveProgressController
from otis_culling.workflows.events import RunPhase


def test_scanning_analyzing_grouping_ready_states_never_fake_100():
    progress=LiveProgressController()
    progress.phase(RunPhase.SCANNING)
    assert progress.percent<100
    progress.phase(RunPhase.ANALYZING,total=845)
    progress.advance(523,845)
    assert progress.analyzed==523
    assert progress.total==845
    assert progress.percent<100
    assert progress.label.startswith("Chấm ảnh")
    progress.advance(845,845)
    assert progress.percent<100
    progress.phase(RunPhase.GROUPING)
    assert progress.percent<100
    progress.complete()
    assert progress.percent==100


def test_issue_lane_selection_tracks_selected_issue():
    progress=LiveProgressController()
    progress.select_lane("BLUR")
    assert progress.selected_lane=="BLUR"
    progress.select_lane("EYES_CLOSED")
    assert progress.selected_lane=="EYES_CLOSED"
