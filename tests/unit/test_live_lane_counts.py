from otis_culling.desktop.live_lanes import LiveLanePanel
from v3_records import photo


def test_counts_cover_all_records_and_survive_resume(qtbot, tmp_path):
    panel = LiveLanePanel(max_recent_records=16)
    qtbot.addWidget(panel)
    panel.start("r", 1)
    for i in range(40):
        record = photo(tmp_path, f"{i}.jpg", issues=["MOTION_BLUR"] if i < 30 else ["EYES_CLOSED"])
        record.decision.group_id = "S-a" if i < 4 else None
        assert panel.push(record, run_id="r", generation=1)
    assert panel.lane_counts() == {"ANY": 40, "BLUR": 30, "EYES_CLOSED": 10, "DUPLICATE": 1}
    panel.start("r2", 2, keep_counts=True)
    assert panel.lane_counts()["ANY"] == 40
    panel.start("r3", 3)
    assert panel.lane_counts()["ANY"] == 0


def test_speed_text(qtbot):
    panel = LiveLanePanel()
    qtbot.addWidget(panel)
    panel.set_speed(2.44, 370)
    assert panel.speed_label.text() == "2,4 ảnh/giây · còn khoảng 6 phút"
    panel.set_speed(3.0, 42)
    assert panel.speed_label.text() == "3,0 ảnh/giây · còn khoảng 42 giây"
    panel.set_speed(None, None)
    assert panel.speed_label.text() == ""
