"""A view-only results toggle must never change a completed decision."""
from io import BytesIO
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QStyleOptionViewItem

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoGrid, PhotoListModel


def test_toggle_only_changes_paint_and_badge_hit_geometry(qtbot):
    png = BytesIO()
    Image.new("RGB", (120, 80), "red").save(png, format="PNG")
    path = Path("not-on-disk.jpg")
    record = PhotoAnalysis(PhotoAsset("one", path, path.parent, path.name),
                           PhotoDecision("one", issues={"BLUR"}, auto_keep=False),
                           thumbnail_png=png.getvalue(), status="OK")
    model = PhotoListModel()
    model.replace([record])
    grid = PhotoGrid(model)
    qtbot.addWidget(grid)
    index = model.index(0)
    grid.setCurrentIndex(index)
    resets, requests = [], []
    model.modelReset.connect(lambda: resets.append(True))
    grid.thumbnailNeeded.connect(requests.append)
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, 240, 280)
    delegate = grid.card_delegate
    center = delegate.image_rect(option.rect).center()

    def render():
        canvas = QImage(240, 280, QImage.Format.Format_RGB32)
        canvas.fill(Qt.GlobalColor.black)
        painter = QPainter(canvas)
        try:
            delegate.paint(painter, option, index)
        finally:
            painter.end()
        return canvas.pixelColor(center).red()

    assert delegate.badge_layout(option.rect, record.decision.issues)
    dimmed = render()
    grid.set_show_results(False)
    assert delegate.badge_layout(option.rect, record.decision.issues) == ()
    assert render() > dimmed
    grid.set_show_results(True)
    assert render() == dimmed
    assert model.get(index) is record
    assert grid.currentIndex() == index
    assert record.decision.issues == {"BLUR"}
    assert record.decision.auto_keep is False
    assert resets == requests == []


def test_v5_window_defaults_off_and_checkbox_synchronizes(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "state", workflow_version=3)
    qtbot.addWidget(window)
    try:
        assert not window.grid.show_results
        assert not window.show_results_toggle.isChecked()
        window.show_results_toggle.click()
        assert window.grid.show_results
        window.set_show_filter_results(False)
        assert not window.grid.show_results
        assert not window.show_results_toggle.isChecked()
    finally:
        window.close()


def test_reopen_defaults_off_without_reclassifying_saved_decisions(qtbot, tmp_path):
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    album = tmp_path / "album"
    album.mkdir()
    path = album / "a.jpg"
    Image.new("RGB", (96, 64), "red").save(path)
    record = PhotoAnalysis(PhotoAsset("one", path, album, path.name),
                           PhotoDecision("one", override=False),
                           status="OK", workflow_version=3)
    record.source_fingerprints = capture_source_fingerprints((path,))
    window = MainWindow(data_dir=tmp_path / "state", workflow_version=3)
    qtbot.addWidget(window)
    try:
        entry = window.session_catalog.record_run(
            album, None, source_mode=window.settings.source_mode,
            records=[record], settings=window.settings)
        window.set_show_filter_results(True)
        window.reopen_history_entry(entry)
        qtbot.waitUntil(lambda: not window._active_workers(), timeout=10000)
        assert window.analysis_finished
        assert not window.grid.show_results
        assert not window.show_results_toggle.isChecked()
        assert window.model.find("one").decision.override is False
        assert len(window.session_catalog.list_runs()) == 1
        window.set_show_filter_results(True)
        assert window.model.find("one").decision.override is False
        assert len(window.session_catalog.list_runs()) == 1
    finally:
        window.close()
