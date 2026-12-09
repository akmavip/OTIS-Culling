"""The actual settings action must not reuse changed-source metrics."""
from dataclasses import replace
from hashlib import sha256
import os

from PIL import Image
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication
from otis_culling.app import MainWindow, SettingsDialog
from otis_culling.engine import analyze_folder


def session(qtbot, tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    photo = source / "frame.bmp"
    Image.new("RGB", (80, 60), (140, 30, 60)).save(photo)
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.source_folder = source
    window.preview_complete = True
    window._analysis_done(analyze_folder(source))
    return window, photo


def test_actual_settings_invalidates_same_size_mtime_source_and_preserves_manual(qtbot, tmp_path, monkeypatch):
    window, path = session(qtbot, tmp_path)
    record = window.model.analyses[0]
    run_id = window._active_catalog_run_id
    assert record.phash is not None
    window.set_manual_choice(record.asset.asset_id, False)
    initial_stat = path.stat()
    Image.new("RGB", (80, 60), (30, 140, 60)).save(path)
    assert path.stat().st_size == initial_stat.st_size
    os.utime(path, ns=(initial_stat.st_atime_ns, initial_stat.st_mtime_ns))
    changed_sha = sha256(path.read_bytes()).hexdigest()
    assert changed_sha != record.source_fingerprints[str(path)]["sha256"]

    def apply():
        dialog = next(widget for widget in QApplication.topLevelWidgets()
                      if isinstance(widget, SettingsDialog) and widget.isVisible())
        dialog.duplicate.setValue(60)
        dialog.accept()
        if dialog.isVisible():
            dialog.reject()

    QTimer.singleShot(0, apply)
    window.otis_actions.menu_actions["settings"].trigger()
    after = window.model.find(record.asset.asset_id)
    assert after.phash is None
    assert after.color_signature is None and after.sharpness is None
    assert "METRICS_CACHE_STALE_REANALYZE" in after.diagnostics
    assert after.decision.override is False
    assert window.session_catalog.load_run(run_id)[0].phash is None
    assert window.session_catalog.load_run(run_id)[0].decision.override is False
    assert window.settings.duplicate_sensitivity == 60
    assert sha256(path.read_bytes()).hexdigest() == changed_sha
    from otis_culling.desktop.errors_page import ErrorDialog
    def inspect_retry(dialog):
        assert record.asset.asset_id in dialog.details["affected_assets"]
        assert dialog.retry_button.isEnabled()
        return dialog.DialogCode.Rejected
    monkeypatch.setattr(ErrorDialog, "exec", inspect_retry)
    window.open_errors()


def _delayed_validation(monkeypatch):
    from threading import Event
    from PySide6.QtCore import QThread
    from otis_culling.desktop import reclassification_worker
    from otis_culling.sources.fingerprints import FingerprintCancelled
    started, release = Event(), Event()
    on_gui_thread = []
    original = reclassification_worker.build_reclassification_contexts

    def delayed(records, **kwargs):
        on_gui_thread.append(QThread.currentThread() == QApplication.instance().thread())
        started.set()
        while not release.wait(.005):
            if kwargs["should_cancel"]():
                raise FingerprintCancelled()
        return original(records, **kwargs)

    monkeypatch.setattr(reclassification_worker, "build_reclassification_contexts", delayed)
    return started, release, on_gui_thread


def _save_settings_and_close(window, captured):
    dialog = next(widget for widget in QApplication.topLevelWidgets()
                  if isinstance(widget, SettingsDialog) and widget.isVisible())
    dialog.duplicate.setValue(60)
    dialog.accept()
    captured.append(dialog.save_error.text() if dialog.isVisible() else "")
    if dialog.isVisible():
        dialog.reject()


def test_settings_verification_runs_off_gui_and_cancel_is_atomic(qtbot, tmp_path, monkeypatch):
    from otis_culling.desktop.evidence_validation_dialog import EvidenceValidationDialog
    window, path = session(qtbot, tmp_path)
    run_id = window._active_catalog_run_id
    before_settings = replace(window.settings)
    before_payload = window.session_catalog.connection.execute(
        "SELECT payload_json FROM run_photo_snapshots WHERE run_id=?", (run_id,)).fetchone()[0]
    started, release, on_gui_thread = _delayed_validation(monkeypatch)
    ticks, messages = [], []
    timer = QTimer(window)
    timer.setInterval(10)

    def cancel_when_running():
        ticks.append(1)
        if started.is_set() and len(ticks) >= 3:
            progress = next(widget for widget in QApplication.topLevelWidgets()
                            if isinstance(widget, EvidenceValidationDialog) and widget.isVisible())
            progress.cancel_button.click()
            timer.stop()

    timer.timeout.connect(cancel_when_running)
    QTimer.singleShot(0, lambda: _save_settings_and_close(window, messages))
    timer.start()
    try:
        window.otis_actions.menu_actions["settings"].trigger()
    finally:
        timer.stop()
        release.set()
    assert len(ticks) >= 3 and on_gui_thread == [False]
    assert messages and "hủy" in messages[0]
    assert window.settings == before_settings == window.session_store.load_settings()
    assert window._settings_worker is None
    after_payload = window.session_catalog.connection.execute(
        "SELECT payload_json FROM run_photo_snapshots WHERE run_id=?", (run_id,)).fetchone()[0]
    assert after_payload == before_payload


def test_source_switch_during_settings_validation_discards_old_result(qtbot, tmp_path, monkeypatch):
    window, path = session(qtbot, tmp_path)
    old_run = window._active_catalog_run_id
    before_settings = replace(window.settings)
    replacement = tmp_path / "new-source"
    replacement.mkdir()
    Image.new("RGB", (80, 60), (20, 100, 150)).save(replacement / "different.jpg")
    started, release, _ = _delayed_validation(monkeypatch)
    timer = QTimer(window)
    timer.setInterval(10)
    messages = []

    def switch_when_running():
        if started.is_set():
            window.set_source_folder(replacement)
            release.set()
            timer.stop()

    timer.timeout.connect(switch_when_running)
    QTimer.singleShot(0, lambda: _save_settings_and_close(window, messages))
    timer.start()
    try:
        window.otis_actions.menu_actions["settings"].trigger()
    finally:
        timer.stop()
        release.set()
    qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    assert messages and "đã thay đổi" in messages[0]
    assert window.source_folder == replacement
    assert window._active_catalog_run_id is None and not window.analysis_finished
    assert window.settings == before_settings == window.session_store.load_settings()
    assert [row.asset.relative_path for row in window.model.analyses] == ["different.jpg"]
    assert window.session_catalog.load_run(old_run)[0].phash is not None
