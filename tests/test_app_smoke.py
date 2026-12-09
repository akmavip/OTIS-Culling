from pathlib import Path
import os
import shutil
import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from otis_culling.app import MainWindow


@pytest.fixture(autouse=True)
def isolate_optional_proprietary_models(monkeypatch, tmp_path):
    monkeypatch.setenv("OTIS_CULLING_FACE_LANDMARKER", str(tmp_path / "unavailable.task"))
    monkeypatch.setenv("OTIS_CULLING_BLINKCNN", str(tmp_path / "unavailable.onnx"))


def _make_data(folder: Path):
    rgb = np.zeros((180, 260, 3), dtype=np.uint8)
    rgb[:, :] = (150, 80, 30)
    Image.fromarray(rgb).save(folder / "first.jpg")
    shutil.copyfile(folder / "first.jpg", folder / "second.jpg")
    rgb[::5] = (255, 255, 255)
    rgb[:, ::5] = (10, 10, 10)
    Image.fromarray(rgb).save(folder / "different.jpg")
    ts = (folder / "first.jpg").stat().st_mtime
    for file in folder.glob("*.jpg"):
        os.utime(file, (ts, ts))


def test_main_window_has_source_and_review_controls(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(window)
    assert window.windowTitle() == "OTIS_CULLING"
    assert window.analyze_button.text() == "Phân tích"
    assert window.model.rowCount() == 0
    assert window.progress_bar.value() == 0


def test_source_preview_then_real_analysis_and_manual_keep(qtbot, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    _make_data(source)
    window = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(window)
    window.set_source_folder(source)
    qtbot.waitUntil(lambda: window.preview_complete, timeout=30000)
    assert window.model.rowCount() == 3
    assert not window.analysis_finished
    assert window.analyze_button.isEnabled()
    assert "Ảnh" in window.status_label.text()
    window.start_analysis()
    qtbot.waitUntil(lambda: window.analysis_finished, timeout=60000)
    assert len(window.model.analyses) == 3
    assert window.progress_bar.value() == 100
    assert sum(not x.decision.is_kept for x in window.model.analyses) == 1
    window.set_filter("REJECT")
    assert window.model.rowCount() == 1
    rejected = next(a for a in window.model.analyses if not a.decision.is_kept)
    window.toggle_keep(rejected.asset.asset_id)
    assert rejected.decision.is_kept
    assert "DUPLICATE" in rejected.decision.issues
    assert window.model.rowCount() == 0
    assert window.session_store.load_override(rejected.asset.asset_id) is True


def test_worker_failure_does_not_block_ui_event_loop(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(window)
    # Closes the old modal warning if it incorrectly blocks the UI.
    QTimer.singleShot(50, lambda: [
        widget.close() for widget in QApplication.topLevelWidgets()
        if isinstance(widget, QMessageBox)
    ])
    window._worker_error("synthetic model failure")
    assert window.last_error == "synthetic model failure"
    assert window.analyze_button.isEnabled() is False


def test_windows_fonts_are_registered_for_vietnamese_ui(qtbot, tmp_path):
    from PySide6.QtGui import QFontDatabase
    window = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(window)
    assert "Segoe UI" in QFontDatabase.families()
