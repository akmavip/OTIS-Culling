"""Qt review/settings changes become visible only after durable acceptance."""
from copy import deepcopy

import pytest
from PySide6.QtCore import Qt, QTimer, QItemSelectionModel
from PySide6.QtWidgets import QApplication, QPushButton, QLabel

from otis_culling.app import MainWindow, SettingsDialog
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis


def _session(qtbot, tmp_path, keep=True):
    root = tmp_path / "photos"
    root.mkdir()
    rows = []
    for name in ("a", "b"):
        photo = root / (name + ".jpg")
        photo.write_bytes(b"original " + name.encode())
        decision = PhotoDecision(name, auto_keep=keep, issues={"BLUR", "DUPLICATE"})
        rows.append(PhotoAnalysis(PhotoAsset(name, photo, root, photo.name), decision))
    w = MainWindow(data_dir=tmp_path / "local")
    qtbot.addWidget(w)
    w.source_folder = root
    w.model.replace(rows)
    entry = w.session_catalog.record_run(root, None, source_mode="JPG_PLUS_RAW", records=rows)
    w._active_catalog_run_id = entry.run_id
    w._refresh_counters()
    return w, entry.run_id


def _select_all(w):
    for row in range(w.model.rowCount()):
        w.grid.selectionModel().select(w.model.index(row), QItemSelectionModel.SelectionFlag.Select)


def _capture(w, run):
    db = w.review_history.connection
    snapshot = w.session_catalog.load_run(run)
    return (
        [(r.asset.asset_id, deepcopy(r.decision)) for r in w.model.analyses],
        [(r.asset.asset_id, deepcopy(r.decision)) for r in snapshot],
        w.keep_btn.text(), w.rej_btn.text(), w.undo_button.isEnabled(), w.redo_button.isEnabled(),
        [(r.asset.asset_id, w.review_history.current_override(r.asset.asset_id)) for r in snapshot],
        [tuple(row) for row in db.execute("SELECT * FROM ui_review_history ORDER BY id")],
        w.session_catalog.list_runs()[0],
    )


def _block_catalog(w):
    w.session_catalog.connection.execute("""
        CREATE TRIGGER simulate_disk_error BEFORE UPDATE ON run_photo_snapshots
        WHEN OLD.asset_id='b' BEGIN SELECT RAISE(ABORT,'injected disk failure'); END
    """)


@pytest.mark.parametrize("keep", [True, False], ids=["ACT-026-keep", "ACT-027-reject"])
def test_review_button_catalog_failure_rolls_back_every_selected_photo(qtbot, tmp_path, keep):
    w, run = _session(qtbot, tmp_path, keep=not keep)
    _select_all(w)
    before = _capture(w, run)
    _block_catalog(w)
    button = w.batch_keep_btn if keep else w.batch_reject_btn
    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    assert _capture(w, run) == before
    assert "Không" in w.status_label.text()
    w.session_catalog.connection.execute("DROP TRIGGER simulate_disk_error")
    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    stored = w.session_catalog.load_run(run)
    assert all(r.decision.override is keep and r.decision.revision == 1 for r in stored)
    assert (w.keep_btn.text(), w.rej_btn.text()) == (("Đạt 2", "Lỗi 0") if keep else ("Đạt 0", "Lỗi 2"))
    assert len({r[0] for r in w.review_history.connection.execute(
        "SELECT batch_id FROM ui_review_history")}) == 1
    assert [r.asset.path.read_bytes() for r in stored] == [b"original a", b"original b"]


def test_single_review_and_undo_redo_catalog_failure_preserve_history_across_restart(qtbot, tmp_path):
    w, run = _session(qtbot, tmp_path)
    _block_catalog(w)
    before = _capture(w, run)
    w.set_manual_choice("b", False)
    assert _capture(w, run) == before
    w.session_catalog.connection.execute("DROP TRIGGER simulate_disk_error")
    _select_all(w)
    qtbot.mouseClick(w.batch_reject_btn, Qt.MouseButton.LeftButton)
    _block_catalog(w)
    before = _capture(w, run)
    qtbot.mouseClick(w.undo_button, Qt.MouseButton.LeftButton)
    assert _capture(w, run) == before
    w.session_catalog.connection.execute("DROP TRIGGER simulate_disk_error")
    qtbot.mouseClick(w.undo_button, Qt.MouseButton.LeftButton)
    assert all(r.decision.override is None for r in w.session_catalog.load_run(run))
    w.close()

    reopened = MainWindow(data_dir=tmp_path / "local")
    qtbot.addWidget(reopened)
    reopened._active_catalog_run_id = run
    reopened.model.replace(list(reopened.session_catalog.load_run(run)))
    reopened._refresh_counters()
    assert reopened.redo_button.isEnabled() and not reopened.undo_button.isEnabled()
    _block_catalog(reopened)
    before = _capture(reopened, run)
    qtbot.mouseClick(reopened.redo_button, Qt.MouseButton.LeftButton)
    assert _capture(reopened, run) == before
    reopened.session_catalog.connection.execute("DROP TRIGGER simulate_disk_error")
    qtbot.mouseClick(reopened.redo_button, Qt.MouseButton.LeftButton)
    assert all(r.decision.override is False and r.decision.revision == 3
               for r in reopened.session_catalog.load_run(run))
    assert not reopened.redo_button.isEnabled()


def test_act038_failed_settings_save_keeps_draft_open_for_retry(qtbot, tmp_path):
    w, run = _session(qtbot, tmp_path)
    w.analysis_finished = True
    flags = []
    def edit():
        d = next(widget for widget in QApplication.topLevelWidgets()
                 if isinstance(widget, SettingsDialog) and widget.isVisible())
        save = next(b for b in d.findChildren(QPushButton) if b.text() == "Xong")
        d.duplicate.setValue(0)
        w.session_catalog.connection.execute("PRAGMA query_only=ON")
        try:
            qtbot.mouseClick(save, Qt.MouseButton.LeftButton)
            flags.extend([d.isVisible(), d.duplicate.value() == 0,
                          w.settings.duplicate_sensitivity == 50,
                          w.session_store.load_settings().duplicate_sensitivity == 50,
                          any("Không" in label.text() and label.isVisible()
                              for label in d.findChildren(QLabel)),
                          all("DUPLICATE" in r.decision.issues for r in w.model.analyses)])
        finally:
            w.session_catalog.connection.execute("PRAGMA query_only=OFF")
            if d.isVisible():
                qtbot.mouseClick(save, Qt.MouseButton.LeftButton)
            if d.isVisible():
                d.reject()
    QTimer.singleShot(0, edit)
    w.otis_actions.menu_actions["settings"].trigger()
    assert flags == [True] * 6
    assert w.settings.duplicate_sensitivity == 0
    assert all("DUPLICATE" not in r.decision.issues for r in w.model.analyses)
    w.close()
    fresh = MainWindow(data_dir=tmp_path / "local")
    qtbot.addWidget(fresh)
    assert fresh.settings.duplicate_sensitivity == 0


def test_act039_escape_discards_draft_including_stored_settings(qtbot, tmp_path):
    w, run = _session(qtbot, tmp_path)
    original = deepcopy(w.settings)
    def cancel():
        d = next(x for x in QApplication.topLevelWidgets() if isinstance(x, SettingsDialog) and x.isVisible())
        d.eye.setValue(1)
        qtbot.keyClick(d, Qt.Key.Key_Escape)
    QTimer.singleShot(0, cancel)
    w.otis_actions.menu_actions["settings"].trigger()
    assert w.settings == original and w.session_store.load_settings() == original


def test_concurrent_stale_window_cannot_revert_newer_snapshot(qtbot, tmp_path):
    original, run = _session(qtbot, tmp_path)
    other = MainWindow(data_dir=tmp_path / "local")
    qtbot.addWidget(other)
    other._active_catalog_run_id = run
    other.model.replace(list(other.session_catalog.load_run(run)))
    original.set_manual_choice("a", False)
    before = _capture(original, run)
    other.set_manual_choice("a", True)
    assert _capture(original, run) == before
    assert other.model.find("a").decision.override is None
    assert "Không" in other.status_label.text()


def test_act038_catalog_failure_reverts_preference_and_reclassified_snapshot(qtbot, tmp_path):
    w, run = _session(qtbot, tmp_path)
    w.analysis_finished = True
    _block_catalog(w)
    initial = _capture(w, run)
    kept_open = []
    def attempt():
        dialog = next(d for d in QApplication.topLevelWidgets()
                      if isinstance(d, SettingsDialog) and d.isVisible())
        dialog.duplicate.setValue(0)
        try:
            dialog.accept()
            kept_open.append(dialog.isVisible())
        finally:
            dialog.reject()
    QTimer.singleShot(0, attempt)
    w.open_settings()
    assert kept_open == [True]
    assert w.settings.duplicate_sensitivity == w.session_store.load_settings().duplicate_sensitivity == 50
    assert _capture(w, run) == initial


def test_undo_in_second_run_never_consumes_first_runs_history(qtbot, tmp_path):
    w, first = _session(qtbot, tmp_path)
    w.set_manual_choice("a", False)
    rows = list(w.session_catalog.load_run(first))
    second = w.session_catalog.record_run(tmp_path / "photos", None, source_mode="JPG_PLUS_RAW", records=rows)
    w._active_catalog_run_id = second.run_id
    w.model.replace(rows)
    w._refresh_counters()
    assert not w.undo_button.isEnabled()
    w.undo_review()
    assert w.session_catalog.load_run(first)[0].decision.override is False
    assert w.session_catalog.load_run(second.run_id)[0].decision.override is False
    w._active_catalog_run_id = first
    w.model.replace(list(w.session_catalog.load_run(first)))
    w._refresh_counters()
    assert w.undo_button.isEnabled()
    w.undo_review()
    assert w.session_catalog.load_run(first)[0].decision.override is None
    assert w.session_catalog.load_run(second.run_id)[0].decision.override is False


def _show_preview_asset(window, tmp_path, asset_id):
    root = tmp_path / ("folder-" + asset_id)
    path = root / (asset_id + ".jpg")
    record = PhotoAnalysis(
        PhotoAsset(asset_id, path, root, path.name),
        PhotoDecision(asset_id, override=window.review_history.current_override(asset_id)),
        status="PENDING",
    )
    window.model.replace([record])
    window._refresh_counters()
    return record


def test_pre_analysis_undo_skips_newer_actions_from_another_folder(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "local")
    qtbot.addWidget(window)
    _show_preview_asset(window, tmp_path, "a")
    window.set_manual_choice("a", True)
    _show_preview_asset(window, tmp_path, "b")
    window.set_manual_choice("b", False)

    record = _show_preview_asset(window, tmp_path, "a")
    qtbot.mouseClick(window.undo_button, Qt.MouseButton.LeftButton)
    assert record.decision.override is None
    assert window.review_history.current_override("b") is False
    assert not window.undo_button.isEnabled()


def test_pre_analysis_new_action_preserves_redo_in_another_folder(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "local")
    qtbot.addWidget(window)
    _show_preview_asset(window, tmp_path, "a")
    window.set_manual_choice("a", False)
    qtbot.mouseClick(window.undo_button, Qt.MouseButton.LeftButton)
    _show_preview_asset(window, tmp_path, "b")
    assert not window.redo_button.isEnabled()
    window.set_manual_choice("b", True)

    record = _show_preview_asset(window, tmp_path, "a")
    assert window.redo_button.isEnabled()
    qtbot.mouseClick(window.redo_button, Qt.MouseButton.LeftButton)
    assert record.decision.override is False
    assert window.review_history.current_override("b") is True


def test_unreadable_photo_counts_match_current_view_and_run_history(qtbot, tmp_path):
    window, _ = _session(qtbot, tmp_path)
    root = tmp_path / "source"
    root.mkdir()
    path = root / "broken.jpg"
    path.write_bytes(b"unreadable fixture")
    record = PhotoAnalysis(
        PhotoAsset("broken", path, root, path.name),
        PhotoDecision("broken", auto_keep=False, issues={"UNREADABLE"}),
        status="UNREADABLE",
    )
    window.model.replace([record])
    window._refresh_counters()
    entry = window.session_catalog.record_run(
        root, None, source_mode="JPG_PLUS_RAW", records=[record],
    )
    assert (window.keep_btn.text(), window.rej_btn.text()) == (
        f"Đạt {entry.kept}", f"Lỗi {entry.rejected}",
    )
    assert entry.kept == 0


def test_run_settings_failure_rolls_back_global_preferences_and_decisions(qtbot, tmp_path):
    from dataclasses import replace
    import sqlite3

    window, run = _session(qtbot, tmp_path)
    initial = _capture(window, run)
    prior = window.session_store.load_settings()
    window.session_catalog.connection.execute("""
        CREATE TRIGGER fail_run_configuration
        BEFORE UPDATE OF settings_json ON session_catalog
        BEGIN SELECT RAISE(ABORT,'injected run settings failure'); END
    """)
    with pytest.raises(sqlite3.Error, match="injected run settings failure"):
        window._commit_settings(replace(prior, duplicate_sensitivity=0), reclassify=True)
    assert window.settings == prior
    assert window.session_store.load_settings() == prior
    assert _capture(window, run) == initial
