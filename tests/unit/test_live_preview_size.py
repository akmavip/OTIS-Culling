from otis_culling.desktop.live_lanes import PREVIEW_SIZE, LiveLanePanel


def test_preview_is_small(qtbot):
    panel = LiveLanePanel()
    qtbot.addWidget(panel)
    assert PREVIEW_SIZE == (160, 120)
    assert (panel.preview_label.width(), panel.preview_label.height()) == PREVIEW_SIZE
