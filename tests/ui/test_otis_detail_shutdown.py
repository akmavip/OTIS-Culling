from threading import Event

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.detail_dialog import _VerifiedDetailWorker
from otis_culling.engine import PhotoAnalysis


def test_closing_completed_run_waits_for_active_detail_verification(qtbot, tmp_path, monkeypatch):
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.show()
    release = Event()
    entered = Event()

    def verify(worker):
        entered.set()
        release.wait(5)

    monkeypatch.setattr(_VerifiedDetailWorker, "run", verify)
    record = PhotoAnalysis(PhotoAsset("a", tmp_path / "a.jpg", tmp_path, "a.jpg"), PhotoDecision("a"))
    record.source_fingerprints = {"a": {}}
    window.model.replace([record])
    window.analysis_finished = True
    observed = []

    def request_close():
        if not entered.is_set():
            QTimer.singleShot(10, request_close)
            return
        event = QCloseEvent()
        window.closeEvent(event)
        observed.append((event.isAccepted(), window._review_history_closed))
        release.set()
        # Ensure a failing old build also exits its nested modal loop.
        from PySide6.QtWidgets import QApplication
        modal = QApplication.activeModalWidget()
        if modal is not None:
            modal.reject()

    QTimer.singleShot(10, request_close)
    window.open_photo("a")
    qtbot.waitUntil(lambda: window._review_history_closed, timeout=5000)
    assert observed == [(False, False)]
