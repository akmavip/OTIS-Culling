"""CM04: 10k records remain model-only; Qt creates no widget per asset."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QWidget

from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid, PhotoListModel


def _record(index: int, *, keep=True):
    name = f"DSC_{index:05d}.JPG"
    asset = PhotoAsset(asset_id=str(index), path=Path("C:/photos") / name,
                       root=Path("C:/photos"), relative_path=name)
    return PhotoAnalysis(asset=asset, decision=PhotoDecision(str(index), auto_keep=keep),
                         status="OK")


def test_virtual_model_handles_ten_thousand_without_card_widgets(qtbot):
    model = PhotoListModel()
    grid = PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(1024, 700)
    model.replace([_record(i) for i in range(10000)])
    grid.show()
    assert model.rowCount() == 10000
    assert len(grid.findChildren(QWidget)) < 30
    assert model.find("9000").asset.asset_id == "9000"
    model.upsert(_record(9000, keep=False))
    assert model.rowCount() == 10000
    model.set_filter("REJECT")
    assert model.rowCount() == 1
    model.upsert(_record(9000, keep=True))
    assert model.rowCount() == 0
