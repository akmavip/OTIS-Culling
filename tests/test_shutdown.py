"""Regressions: Qt shutdown must not trap a running worker in a modal dialog."""
from pathlib import Path

import numpy as np
from PIL import Image
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QMessageBox

from otis_culling.app import MainWindow
from otis_culling.core import CullingSettings
from otis_culling.engine import analyze_folder


class CooperativeFakeWorker(QThread):
    """A real QThread that stops only when interruption is requested."""

    def run(self):
        while not self.isInterruptionRequested():
            self.msleep(15)


def test_close_requests_interruption_and_closes_after_worker_stops(qtbot, monkeypatch, tmp_path):
    window = MainWindow(data_dir=tmp_path / "private_app_data")
    qtbot.addWidget(window)
    window.show()
    worker = CooperativeFakeWorker(window)
    window._preview_worker = worker

    def unexpected_modal(*args, **kwargs):
        raise AssertionError("Closing must never open a modal info dialog")

    monkeypatch.setattr(QMessageBox, "information", unexpected_modal)
    worker.start()
    try:
        qtbot.waitUntil(worker.isRunning, timeout=5000)
        window.close()
        assert worker.isInterruptionRequested(), "Close must request worker cancellation"
        qtbot.waitUntil(lambda: worker.isFinished(), timeout=5000)
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=5000)
    finally:
        worker.requestInterruption()
        worker.wait(3000)
        window._preview_worker = None
        window.close()


def test_analysis_cancellation_skips_remaining_photos_and_group_finalization(tmp_path):
    for name in ("one.jpg", "two.jpg", "three.jpg"):
        Image.fromarray(np.full((64, 64, 3), 120, dtype=np.uint8), "RGB").save(
            tmp_path / name
        )
    seen = []
    cancelled = False

    def on_photo(record, index, total):
        nonlocal cancelled
        seen.append(record.asset.path.name)
        cancelled = True

    results = analyze_folder(
        tmp_path,
        CullingSettings(),
        on_photo=on_photo,
        should_cancel=lambda: cancelled,
    )
    assert seen == ["one.jpg"]
    assert len(results) == 1
    assert results[0].decision.group_id is None
