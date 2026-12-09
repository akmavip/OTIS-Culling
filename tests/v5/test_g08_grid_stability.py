"""Resize bursts must not repeatedly invalidate the justified gallery."""
from pathlib import Path
from time import perf_counter
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QStyleOptionViewItem
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid, PhotoListModel


def rows(count):
    result = []
    for i in range(count):
        w, h = ((200, 300), (300, 200), (200, 200))[i % 3]
        name = f"{i}.jpg"
        result.append(PhotoAnalysis(PhotoAsset(str(i), Path(name), Path("."), name,
                                               width=w, height=h),
                                    PhotoDecision(str(i)), status="OK"))
    return result


def test_resize_burst_uses_one_committed_width_and_retains_selection(qtbot):
    model = PhotoListModel()
    model.replace(rows(90))
    grid = PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(730, 520)
    grid.show()
    qtbot.waitUntil(lambda: grid.visualRect(model.index(1, 0)).isValid()
                    and not grid._gallery_resize_timer.isActive())
    grid.setCurrentIndex(model.index(1, 0))
    assert grid.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOn
    width = grid.gallery_layout_width()
    calls = []
    real_layout = grid.doItemsLayout
    def layout():
        calls.append(grid.gallery_layout_width())
        real_layout()
    grid.doItemsLayout = layout
    option = QStyleOptionViewItem()
    for size in (719, 720, 721, 722, 723, 724):
        grid.resize(size, 520)
        grid.card_delegate.sizeHint(option, model.index(1, 0))
        assert grid.gallery_layout_width() == width
    qtbot.waitUntil(lambda: not grid._gallery_resize_timer.isActive())
    assert grid.gallery_layout_width() != width
    assert len(calls) == 1
    assert model.get(grid.currentIndex()).asset.asset_id == "1"
    before = [grid.card_delegate.sizeHint(option, model.index(i, 0)) for i in range(12)]
    grid.resize(724, 7000)
    qtbot.waitUntil(lambda: not grid._gallery_resize_timer.isActive())
    after = [grid.card_delegate.sizeHint(option, model.index(i, 0)) for i in range(12)]
    assert before == after


def test_same_geometry_thumbnail_update_does_not_invalidate_layout(qtbot):
    import struct
    model = PhotoListModel()
    records = rows(20)
    model.replace(records)
    grid = PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(730, 520)
    grid.show()
    qtbot.waitUntil(lambda: grid.visualRect(model.index(1, 0)).isValid())
    grid.card_delegate.sizeHint(QStyleOptionViewItem(), model.index(1, 0))
    cached = grid.gallery_rows.sizes[:]
    record = records[0]
    record.thumbnail_png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 200, 300)
    model.upsert(record, thumbnail_only=True)
    assert grid.gallery_rows.sizes == cached


def test_grid_filter_action_timing_with_10000_records(qtbot):
    model = PhotoListModel()
    model.replace(rows(10000))
    grid = PhotoGrid(model)
    qtbot.addWidget(grid)
    grid.resize(1024, 700)
    started = perf_counter()
    model.set_filter("REJECT")
    elapsed_ms = (perf_counter() - started)*1000
    print(f"V5_GRID_FILTER_DISPATCH_MS={elapsed_ms:.3f}")
    assert model.rowCount() == 0
    # Timing is measured, not a fake hard platform-dependent pass criterion.
