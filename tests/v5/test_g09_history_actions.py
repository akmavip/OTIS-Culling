"""History controls distinguish saved results from missing source repair."""
from types import SimpleNamespace
from pathlib import Path

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QMessageBox

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.history_dialog import HistoryDialog
from otis_culling.engine import PhotoAnalysis
from otis_culling.storage.session_catalog import SessionCatalog


def test_history_action_gates_follow_selected_entry(qtbot, tmp_path, monkeypatch):
    source = tmp_path / "album"
    source.mkdir()
    absent = tmp_path / "missing"
    def row(key, root):
        return SimpleNamespace(run_id=key, source_root=root, raw_root=None,
                               created_at_utc="2026-11-27T10:00:00",
                               total=1, kept=1, rejected=0, review_count=0)
    dialog = HistoryDialog(SimpleNamespace(list_runs=lambda: [row("a", source), row("b", absent)]))
    qtbot.addWidget(dialog)
    assert dialog.open_button.text() == "M\u1edf k\u1ebft qu\u1ea3"
    assert dialog.open_button.isEnabled()
    assert not dialog.relink_button.isEnabled()
    dialog.runs_list.setCurrentRow(1)
    assert dialog.relink_button.isEnabled()
    assert dialog.open_button.isEnabled()
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    dialog.open_button.click()
    assert warnings and dialog.selected_entry is None
    assert dialog.runs_list.currentItem().toolTip() == str(absent)
    assert dialog.copy_selected_path()
    assert QGuiApplication.clipboard().text() == str(absent)
    dialog.runs_list.setCurrentRow(-1)
    assert not dialog.relink_button.isEnabled()
    assert not dialog.open_button.isEnabled()
    assert not dialog.forget_button.isEnabled()
    assert not dialog.preferences_button.isEnabled()
    assert not dialog.copy_path_button.isEnabled()


def test_history_card_refreshes_latest_before_open(qtbot, tmp_path, monkeypatch):
    album = tmp_path / "album"
    album.mkdir()
    w = MainWindow(tmp_path / "state", workflow_version=3)
    qtbot.addWidget(w)
    try:
        actions = w.otis_actions
        def row(key):
            return SimpleNamespace(run_id=key, source_root=album, raw_root=None,
                                   total=1, kept=1, rejected=0, review_count=0,
                                   created_at_utc="2026-11-27T10:00:00")
        actions.latest = row("old")
        monkeypatch.setattr(actions, "refresh_history", lambda: setattr(actions, "latest", row("new")))
        opened = []
        monkeypatch.setattr(w, "reopen_history_entry", lambda item: opened.append(item.run_id))
        actions.reopen_latest()
        assert opened == ["new"]
    finally:
        w.close()


def test_forget_confirmation_preserves_original_and_disables_empty_actions(qtbot, tmp_path, monkeypatch):
    album = tmp_path / "album"
    album.mkdir()
    path = album / "original.jpg"
    Image.new("RGB", (64, 48), "red").save(path)
    before = path.read_bytes()
    record = PhotoAnalysis(PhotoAsset("one", path, album, path.name),
                           PhotoDecision("one", override=True), status="OK")
    catalog = SessionCatalog(tmp_path / "store" / "runs.db")
    catalog.record_run(album, None, source_mode="JPG_PLUS_RAW", records=[record])
    dialog = HistoryDialog(catalog)
    qtbot.addWidget(dialog)
    try:
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
        dialog.forget_button.click()
        assert len(catalog.list_runs()) == 1
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
        dialog.forget_button.click()
        assert not catalog.list_runs()
        assert path.read_bytes() == before
        assert not dialog.open_button.isEnabled()
        assert not dialog.relink_button.isEnabled()
        assert not dialog.forget_button.isEnabled()
        assert not dialog.copy_path_button.isEnabled()
    finally:
        dialog.close()
        catalog.close()
