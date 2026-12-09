"""CM18 real screen bounds: critical actions remain reachable at spec widths."""
import pytest
from PySide6.QtCore import QPoint
from otis_culling.app import MainWindow


@pytest.mark.parametrize("width,height",[
    (1024,700),(1366,768),(1600,1000),(1920,1080)
])
def test_critical_toolbar_actions_not_outside_window(qtbot,tmp_path,width,height):
    w=MainWindow(data_dir=tmp_path/f"data-{width}")
    qtbot.addWidget(w)
    w.resize(width,height)
    w.show()
    qtbot.wait(50)
    required=(w.general_settings_button,w.settings_button,w.transfer_button,
              w.history_button,w.view_grid_btn,w.mode)
    for button in required:
        assert button.isVisible(),f"Not visible at {width}: {button.accessibleName()}"
        top=button.mapTo(w,QPoint(0,0))
        assert top.x()>=0 and top.y()>=0,button.accessibleName()
        assert top.x()+button.width()<=w.width(), (
            f"Action clipped at {width}: {button.accessibleName()} rect x={top.x()} w={button.width()}"
        )
        assert top.y()+button.height()<=w.height(),button.accessibleName()
