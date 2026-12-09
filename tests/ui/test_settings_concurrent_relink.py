"""A second window may relink a run while Settings is verifying its old source."""
from dataclasses import replace
from hashlib import sha256
from threading import Event

from PIL import Image
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication, QFileDialog

from otis_culling.app import MainWindow, SettingsDialog
from otis_culling.desktop import reclassification_worker
from otis_culling.desktop.history_dialog import HistoryDialog
from otis_culling.engine import analyze_folder


def test_settings_cannot_replace_evidence_after_other_window_relinks(qtbot, tmp_path, monkeypatch):
    original = tmp_path / "original"
    original.mkdir()
    photo = original / "photo.bmp"
    Image.new("RGB", (80, 60), (120, 80, 30)).save(photo)
    original_hash = sha256(photo.read_bytes()).hexdigest()

    first = MainWindow(data_dir=tmp_path / "app")
    second = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(first)
    qtbot.addWidget(second)
    first.show()
    second.show()
    first.source_folder = original
    first.preview_complete = True
    first._analysis_done(analyze_folder(original))
    run_id = first._active_catalog_run_id
    before_settings = replace(first.settings)
    before_record = first.session_catalog.load_run(run_id)[0]
    assert before_record.phash is not None

    validating, release = Event(), Event()
    old_build = reclassification_worker.build_reclassification_contexts

    def wait_for_relink(records, **kwargs):
        validating.set()
        if not release.wait(5):
            raise TimeoutError("The second window did not relink the test folder")
        return old_build(records, **kwargs)

    monkeypatch.setattr(reclassification_worker, "build_reclassification_contexts", wait_for_relink)
    relocated = tmp_path / "relocated"
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(relocated))
    history = HistoryDialog(second.session_catalog, second)
    qtbot.addWidget(history)
    results, errors, errors_from_save = [], [], []
    interval = QTimer(first)
    interval.setInterval(10)

    def relink_when_verified():
        if not validating.is_set():
            return
        interval.stop()
        try:
            original.rename(relocated)
            history.show()
            qtbot.mouseClick(history.open_button, Qt.MouseButton.LeftButton)
            assert history.selected_entry is not None
            assert history.selected_entry.run_id == run_id
            assert history.selected_entry.source_root == relocated
            entry, records, settings = second.session_catalog.load_run_snapshot(run_id)
            results.append((entry.source_root, records[0].decision.revision, settings))
        except Exception as error:
            errors.append(error)
        finally:
            release.set()

    def apply_settings():
        dialog = next(widget for widget in QApplication.topLevelWidgets()
                      if isinstance(widget, SettingsDialog) and widget.isVisible())
        dialog.duplicate.setValue(60)
        dialog.accept()
        if dialog.isVisible():
            errors_from_save.append(dialog.save_error.text())
            dialog.reject()

    interval.timeout.connect(relink_when_verified)
    interval.start()
    QTimer.singleShot(0, apply_settings)
    try:
        first.otis_actions.menu_actions["settings"].trigger()
    finally:
        interval.stop()
        release.set()

    assert not errors
    assert len(errors_from_save) == 1 and "Nguồn của phiên đã được nối lại" in errors_from_save[0]
    assert results == [(relocated, before_record.decision.revision, before_settings)]
    entry, rows, run_settings = second.session_catalog.load_run_snapshot(run_id)
    assert entry.source_root == relocated
    assert rows[0].asset.asset_id == before_record.asset.asset_id
    assert rows[0].decision.override == before_record.decision.override
    assert rows[0].phash == before_record.phash
    assert rows[0].decision.revision == before_record.decision.revision
    assert run_settings == first.settings == first.session_store.load_settings() == before_settings
    assert sha256((relocated / photo.name).read_bytes()).hexdigest() == original_hash
    assert first._settings_worker is None
