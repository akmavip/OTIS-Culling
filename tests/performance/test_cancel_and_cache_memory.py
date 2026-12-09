from hashlib import sha256
from io import BytesIO
from pathlib import Path
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from otis_culling.app import AnalysisWorker
from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid, PhotoListModel


def test_preinterrupted_worker_finishes_without_touching_photos(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr("otis_culling.face.default_model_paths", lambda: (None, None))
    for i in range(30):
        Image.new("RGB",(24,24),(i,44,55)).save(tmp_path/f"{i}.jpg")
    before={p.name:sha256(p.read_bytes()).digest() for p in tmp_path.iterdir()}
    worker=AnalysisWorker(tmp_path,CullingSettings())
    worker.start()
    worker.requestInterruption()
    assert worker.wait(10000)
    assert before=={p.name:sha256(p.read_bytes()).digest() for p in tmp_path.iterdir()}


def test_grid_scrolls_real_thumbnails_under_byte_budget(qtbot):
    image=BytesIO()
    Image.new("RGB",(70,50),"red").save(image,"PNG")
    model=PhotoListModel()
    entries=[]
    for i in range(160):
        asset=PhotoAsset(str(i),Path(f"{i}.jpg"),Path("."),f"{i}.jpg")
        entries.append(PhotoAnalysis(asset,PhotoDecision(asset.asset_id),thumbnail_png=image.getvalue()))
    model.replace(entries)
    grid=PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.card_delegate.max_cache_bytes=50000
    grid.resize(630,480)
    grid.show()
    for row in range(0,160,9):
        grid.scrollTo(model.index(row,0))
        QApplication.processEvents()
        grid.viewport().repaint()
        assert grid.card_delegate._cache_bytes <= grid.card_delegate.max_cache_bytes
    assert grid.card_delegate.cache
    assert len(grid.card_delegate.cache)<model.rowCount()

def test_paused_worker_honors_cancel_and_stops_emitting(qtbot, tmp_path, monkeypatch):
    from threading import Event

    monkeypatch.setattr("otis_culling.face.default_model_paths", lambda: (None, None))
    for index in range(12):
        Image.new("RGB", (24, 24), (index, 44, 55)).save(tmp_path / f"{index}.jpg")
    before = {p.name: sha256(p.read_bytes()).digest() for p in tmp_path.iterdir()}
    paused = Event()
    emitted = []
    worker = AnalysisWorker(tmp_path, CullingSettings())

    def pause_after_first(record):
        emitted.append(record.asset.asset_id)
        if len(emitted) == 1:
            worker.pause()
            paused.set()

    worker.photo.connect(pause_after_first, Qt.ConnectionType.DirectConnection)
    worker.start()
    try:
        assert paused.wait(10)
        assert worker.is_paused
    finally:
        worker.cancel_token.cancel()
        worker.requestInterruption()
        assert worker.wait(10000)
    assert len(emitted) == 1
    assert before == {p.name: sha256(p.read_bytes()).digest() for p in tmp_path.iterdir()}


def test_grid_does_not_cache_null_thumbnails(qtbot):
    model = PhotoListModel()
    asset = PhotoAsset("bad", Path("bad.jpg"), Path("."), "bad.jpg")
    record = PhotoAnalysis(asset, PhotoDecision(asset.asset_id), thumbnail_png=b"bad PNG")
    grid = PhotoGrid(model)
    qtbot.addWidget(grid)
    assert grid.card_delegate._thumbnail_image(record).isNull()
    assert not grid.card_delegate.cache
    assert grid.card_delegate._cache_bytes == 0

def test_small_decoded_thumbnails_are_also_bounded_by_entry_count(qtbot):
    image = BytesIO()
    Image.new("RGB", (1, 1), "red").save(image, "PNG")
    grid = PhotoGrid(PhotoListModel())
    qtbot.addWidget(grid)
    grid.card_delegate.max_cache_entries = 3
    for number in range(6):
        asset = PhotoAsset(str(number), Path(f"{number}.jpg"), Path("."), f"{number}.jpg")
        record = PhotoAnalysis(asset, PhotoDecision(asset.asset_id), thumbnail_png=image.getvalue())
        assert not grid.card_delegate._thumbnail_image(record).isNull()
    assert [key[0] for key in grid.card_delegate.cache] == ["3", "4", "5"]
    assert 0 < grid.card_delegate._cache_bytes < grid.card_delegate.max_cache_bytes
