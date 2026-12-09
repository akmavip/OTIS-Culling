"""Saved source options and actual entrypoints for project-local advanced tools."""
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha1, sha256
from PIL import Image
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from otis_culling.app import MainWindow, SettingsDialog
from otis_culling.desktop.history_dialog import HistoryDialog
from otis_culling.engine import analyze_folder


def photo(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (80, 60), (100, 70, 130)).save(path)


@pytest.mark.parametrize("dual_root", [False, True])
def test_saved_recursive_option_drives_single_and_dual_root_previews(
        qtbot, tmp_path, monkeypatch, dual_root):
    source, raw = tmp_path / "jpg", tmp_path / "raw"
    photo(source / "top.jpg")
    photo(source / "child" / "nested.jpg")
    if dual_root:
        raw.mkdir()
        (raw / "top.CR3").write_bytes(b"temporary camera companion")
        (raw / "child").mkdir()
        (raw / "child" / "nested.CR3").write_bytes(b"nested companion")
    first = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(first)
    def save_without_recursion(dialog):
        dialog.recursive_scan.setChecked(False)
        dialog.accept()
        return dialog.DialogCode.Accepted
    monkeypatch.setattr(SettingsDialog, "exec", save_without_recursion)
    first.open_settings()
    first.close()
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    assert window.settings.recursive_scan is False
    window.set_source_folder(source)
    qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    if dual_root:
        window.set_raw_folder(raw)
        qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    assert [a.relative_path for a in window._preview_assets] == ["top.jpg"]
    if dual_root:
        assert window._preview_assets[0].companions == (raw / "top.CR3",)


def test_single_root_preview_uses_exif_time_without_changing_legacy_id(qtbot, tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    target = source / "photo.jpg"
    exif = Image.Exif()
    exif[36867], exif[36881] = "2026:10:11 13:45:00", "+07:00"
    Image.new("RGB", (80, 60), "red").save(target, exif=exif)
    before = sha256(target.read_bytes()).hexdigest()
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.set_source_folder(source)
    qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    asset = window._preview_assets[0]
    expected = datetime(2026, 10, 11, 6, 45, tzinfo=timezone.utc).timestamp()
    assert asset.captured_at == expected
    assert asset.asset_id == sha1((str(source).casefold()+"|photo.jpg").encode()).hexdigest()
    assert sha256(target.read_bytes()).hexdigest() == before


def _completed(qtbot, tmp_path):
    source = tmp_path / "photos"
    photo(source / "photo.jpg")
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.source_folder = source
    window.preview_complete = True
    window._analysis_done(analyze_folder(source))
    return window


def test_manual_ui_choice_is_learned_and_reset_preserves_review(qtbot, tmp_path, monkeypatch):
    window = _completed(qtbot, tmp_path)
    record = window.model.analyses[0]
    window.toggle_keep(record.asset.asset_id)
    run = window._active_catalog_run_id
    profile = window.session_catalog.preferences.get_for_run(run)
    assert profile is not None and profile.rejected == 1
    from otis_culling.desktop.preferences_dialog import PreferencesDialog
    dialog = PreferencesDialog(window.session_catalog, run, window)
    qtbot.addWidget(dialog)
    dialog.show()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    qtbot.mouseClick(dialog.reset_button, Qt.MouseButton.LeftButton)
    assert window.session_catalog.preferences.get_for_run(run) is None
    assert record.decision.override is False
    assert window.undo_review() == 1
    assert record.decision.override is None


def test_history_buttons_open_real_project_tools(qtbot, tmp_path, monkeypatch):
    from otis_culling.desktop.organization_dialog import MultiRootOrganizationDialog
    from otis_culling.desktop.preferences_dialog import PreferencesDialog
    window = _completed(qtbot, tmp_path)
    history = HistoryDialog(window.session_catalog, window)
    qtbot.addWidget(history)
    opened = []
    monkeypatch.setattr(MultiRootOrganizationDialog, "exec",
                        lambda dialog: opened.append(("organization", dialog.catalog)))
    monkeypatch.setattr(PreferencesDialog, "exec",
                        lambda dialog: opened.append(("preferences", dialog.run_id)))
    history.show()
    qtbot.mouseClick(history.organization_button, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(history.preferences_button, Qt.MouseButton.LeftButton)
    assert opened == [("organization", window.session_catalog),
                      ("preferences", window._active_catalog_run_id)]


def test_changed_scan_scope_keeps_old_history_settings(qtbot, tmp_path):
    window = _completed(qtbot, tmp_path)
    photo(window.source_folder / "child" / "new.jpg")
    old_run = window._active_catalog_run_id
    draft = replace(window.settings, recursive_scan=False)
    window._commit_settings(draft, reclassify=True)
    qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    assert not window.analysis_finished
    assert len(window._preview_assets) == 1
    _, _, old_settings = window.session_catalog.load_run_snapshot(old_run)
    assert old_settings.recursive_scan is True
