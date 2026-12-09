"""CM18: 10,000 virtual Qt items remain model-only with measured timings."""
from pathlib import Path
from time import perf_counter

from PySide6.QtWidgets import QWidget
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoListModel,PhotoGrid


def test_grid_10000_assets_is_model_only_and_measures_timings(qtbot):
    t0=perf_counter()
    records=[
        PhotoAnalysis(PhotoAsset(str(i),Path(f"x{i}.jpg"),Path("."),f"x{i}.jpg"),
                      PhotoDecision(str(i)),status="OK")
        for i in range(10000)
    ]
    model=PhotoListModel()
    grid=PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(1024,700)
    model.replace(records)
    after_load=perf_counter()
    grid.show()
    qtbot.wait(50)
    assert model.rowCount()==10000
    assert len(grid.findChildren(QWidget))<40
    grid.scrollTo(model.index(9999,0))
    qtbot.wait(50)
    after_scroll=perf_counter()
    assert grid.verticalScrollBar().maximum()>0
    print(f"CM18_10K build_and_bind_s={after_load-t0:.4f} scroll_s={after_scroll-after_load:.4f}")
