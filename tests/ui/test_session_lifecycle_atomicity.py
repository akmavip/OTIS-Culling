"""Run identity and visible completion follow durable session state."""
from threading import Event
import sqlite3

from PIL import Image
import pytest
from PySide6.QtCore import QThread
from otis_culling.app import MainWindow
from otis_culling.engine import analyze_folder
from otis_culling.desktop.history_dialog import HistoryDialog


def _source(path):
    path.mkdir()
    Image.new("RGB", (128, 128), (90, 110, 150)).save(path / "photo.jpg")
    return path


def test_new_analysis_detaches_old_catalog_snapshot(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("OTIS_CULLING_FACE_LANDMARKER", str(tmp_path / "no-model"))
    source = _source(tmp_path / "source")
    window = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(window)
    window.set_source_folder(source)
    qtbot.waitUntil(lambda: window.preview_complete and
                    not window._preview_worker.isRunning(), timeout=10000)
    first = window.session_catalog.record_run(source, None, source_mode="JPG_ONLY",
                                              records=analyze_folder(source))
    window._active_catalog_run_id = first.run_id
    window.start_analysis()
    try:
        assert window._active_catalog_run_id is None
        qtbot.waitUntil(lambda: window.analysis_finished, timeout=15000)
        assert window._active_catalog_run_id != first.run_id
    finally:
        window.cancel_analysis()
        qtbot.waitUntil(lambda: not window._analysis_worker.isRunning(), timeout=10000)


def test_failed_session_commit_cannot_publish_completion_or_enable_transfer(
        qtbot, tmp_path, monkeypatch):
    source = _source(tmp_path / "source")
    window = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(window)
    window.source_folder = source
    window.preview_complete = True
    records = analyze_folder(source)

    def disk_failure(*args, **kwargs):
        raise sqlite3.OperationalError("simulated full disk")

    monkeypatch.setattr(window.session_catalog, "record_run", disk_failure)
    window._analysis_done(records)
    assert window.analysis_finished is False
    assert window._active_catalog_run_id is None
    assert window.progress_bar.value() < 100
    assert not window.transfer_button.isEnabled()
    assert "SESSION_SAVE_FAILED" in window.last_error


class _BusyWorker(QThread):
    def __init__(self, release, parent):
        super().__init__(parent)
        self.release = release

    def run(self):
        self.release.wait(10)


@pytest.mark.parametrize("worker_attr", [
    "_preview_worker", "_analysis_worker", "_history_preview_worker",
])
def test_history_cannot_replace_active_run_or_source(
        qtbot, tmp_path, monkeypatch, worker_attr):
    source_a = _source(tmp_path / "source-a")
    source_b = _source(tmp_path / "source-b")
    window = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(window)
    rows_a = analyze_folder(source_a)
    rows_b = analyze_folder(source_b)
    first = window.session_catalog.record_run(source_a, None, source_mode="JPG_ONLY",
                                              records=rows_a)
    other = window.session_catalog.record_run(source_b, None, source_mode="JPG_ONLY",
                                              records=rows_b)
    window.source_folder = source_a
    window._active_catalog_run_id = first.run_id
    window.model.replace(rows_a)
    opened = []

    def select_other(dialog):
        opened.append(True)
        dialog.selected_entry = other
        return dialog.DialogCode.Accepted

    monkeypatch.setattr(HistoryDialog, "exec", select_other)
    release = Event()
    worker = _BusyWorker(release, window)
    setattr(window, worker_attr, worker)
    worker.start()
    qtbot.waitUntil(worker.isRunning)
    try:
        window.open_history()
        assert window.source_folder == source_a
        assert window._active_catalog_run_id == first.run_id
        assert [row.asset.asset_id for row in window.model.analyses] == [
            row.asset.asset_id for row in rows_a]
        assert not opened
    finally:
        release.set()
        worker.wait(5000)
