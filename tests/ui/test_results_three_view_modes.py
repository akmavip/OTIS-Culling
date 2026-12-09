"""CM11: real Qt grid/large/list use one model without triggering analysis."""
from pathlib import Path
from PySide6.QtCore import QSize
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.app import MainWindow


def _record(id):
    asset=PhotoAsset(id,Path("C:/photos")/(id+".jpg"),Path("C:/photos"),id+".jpg")
    return PhotoAnalysis(asset,PhotoDecision(id),status="OK")


def test_three_view_modes_keep_model_and_selection(qtbot,tmp_path):
    window=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(window)
    window.model.replace([_record(str(i)) for i in range(20)])
    grid=window.grid
    original=grid.model()
    first=grid.model().index(0,0)
    grid.setCurrentIndex(first)
    assert grid.currentIndex().row()==0
    for mode in ("LARGE","LIST","GRID"):
        grid.set_display_mode(mode)
        assert grid.display_mode==mode
        assert grid.model() is original
        assert grid.model().rowCount()==20
        assert grid.currentIndex().row()==0
    grid.set_thumbnail_size(260)
    assert grid.card_delegate.card_width==260
    assert grid.model().rowCount()==20


def test_batch_selection_survives_filter_round_trip_and_result_replacement(qtbot, tmp_path):
    from copy import deepcopy
    from PySide6.QtCore import QItemSelectionModel

    window = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(window)
    records = [_record("a"), _record("b"), _record("c")]
    records[1].decision.auto_keep = False
    window.model.replace(records)
    selection = window.grid.selectionModel()
    selection.select(window.model.index(0), QItemSelectionModel.SelectionFlag.Select)
    selection.select(window.model.index(1), QItemSelectionModel.SelectionFlag.Select)

    def selected_ids():
        return {window.model.get(index).asset.asset_id for index in window.grid.selectedIndexes()}

    window.set_filter("KEEP")
    assert selected_ids() == {"a"}
    window.model.replace(deepcopy(records[::-1]))
    assert selected_ids() == {"a"}
    window.set_filter("ALL")
    assert selected_ids() == {"a", "b"}
    window.model.replace([])
    window.model.replace(records)
    assert not selected_ids()
