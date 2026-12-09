"""Preview completion and delayed source refresh must obey window lifetime."""
from threading import Event

from PIL import Image
from PySide6.QtCore import QThread

from otis_culling.app import MainWindow, PreviewWorker, AnalysisWorker
from otis_culling.core import CullingSettings


def test_preview_completion_is_published_after_thread_exit(qtbot, tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    Image.new("RGB", (80, 60), (70, 120, 180)).save(source / "a.jpg")
    entered, release = Event(), Event()
    class SlowReturn(PreviewWorker):
        def run(self):
            super().run()
            entered.set()
            release.wait(5)
    worker = SlowReturn(source)
    completed = []
    worker.completed.connect(completed.append)
    worker.start()
    try:
        qtbot.waitUntil(entered.is_set, timeout=15000)
        qtbot.wait(20)
        assert completed == [], "Source replacement must wait until old preview thread exits"
    finally:
        release.set()
        worker.wait(5000)
    qtbot.waitUntil(lambda: completed == [1])
    assert not worker.isRunning()


def test_delayed_source_switch_cannot_restart_after_window_close(qtbot, tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    Image.new("RGB", (80, 60), (70, 120, 180)).save(source / "a.jpg")
    release = Event()
    class Gate(QThread):
        def run(self):
            release.wait(5)
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.show()
    worker = Gate(window)
    window._preview_worker = worker
    window.source_folder = source
    worker.start()
    qtbot.waitUntil(worker.isRunning)
    window._refresh_source_preview()  # queues the pending replacement
    window.close()
    release.set()
    worker.wait(5000)
    try:
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=5000)
        qtbot.wait(200)
        assert window._preview_worker is worker, "Delayed refresh started a worker on a closed window"
    finally:
        latest = window._preview_worker
        if latest is not None:
            latest.requestInterruption()
            latest.wait(5000)
        window.close()


def test_analysis_owns_immutable_settings_snapshot(tmp_path):
    settings = CullingSettings()
    settings.blur_sensitivity = 23
    worker = AnalysisWorker(tmp_path, settings, [])
    settings.blur_sensitivity = 88
    assert worker.settings.blur_sensitivity == 23


def test_switch_during_scan_discards_previous_album_and_empty_source(qtbot, monkeypatch, tmp_path):
    from otis_culling import app

    first, empty = tmp_path / "first", tmp_path / "empty"
    first.mkdir()
    empty.mkdir()
    Image.new("RGB", (8, 8)).save(first / "old.jpg")
    entered, release = Event(), Event()
    original = app.scan_folder

    def blocked(folder, **options):
        assets = original(folder, **options)
        if folder == first:
            entered.set()
            release.wait(5)
        return assets

    monkeypatch.setattr(app, "scan_folder", blocked)
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.set_source_folder(first)
    try:
        qtbot.waitUntil(entered.is_set)
        window.set_source_folder(empty)
        assert not window.analyze_button.isEnabled()
        release.set()
        qtbot.waitUntil(lambda: window.preview_complete, timeout=5000)
        assert not window.model.analyses and not window._preview_assets
        assert not window.analyze_button.isEnabled()
        window.start_analysis()
        assert window._analysis_worker is None
    finally:
        release.set()
        window.close()
        qtbot.waitUntil(lambda: not window._active_workers())



def test_forced_window_deletion_preserves_running_card_until_finished(qtbot, tmp_path, monkeypatch):
    import shiboken6
    from PySide6.QtCore import QCoreApplication, QEvent
    from otis_culling import app
    from otis_culling.core import PhotoAsset

    entered, release = Event(), Event()

    def decode(asset, service, cancel):
        entered.set()
        release.wait(5)

    monkeypatch.setattr(app, "_decode_source_card", decode)
    window = MainWindow(data_dir=tmp_path / "state")
    window.show()
    asset = PhotoAsset("id", tmp_path / "a.jpg", tmp_path, "a.jpg")
    window._preview_worker = PreviewWorker(tmp_path, parent=window)
    window._card_generation = window._live_generation
    window._request_source_card(asset)
    worker = window._card_worker
    try:
        qtbot.waitUntil(entered.is_set)
        window.close()
        assert window._close_pending and window.isVisible()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        assert not shiboken6.isValid(window)
        assert shiboken6.isValid(worker) and worker.isRunning()
        release.set()
        qtbot.waitUntil(lambda: not shiboken6.isValid(worker))
    finally:
        release.set()
        if shiboken6.isValid(worker):
            worker.wait(5000)
        if shiboken6.isValid(window):
            window.close()
