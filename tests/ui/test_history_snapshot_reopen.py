"""CM13: saved source snapshot reopens instantly and safely rehydrates previews."""
from PIL import Image
from PySide6.QtWidgets import QDialog
from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.history_dialog import HistoryDialog


def test_history_reopen_restores_rejected_review_without_reinference(qtbot,monkeypatch,tmp_path):
    root=tmp_path/"source";root.mkdir()
    file=root/"a.jpg";Image.new("RGB",(100,75),(80,110,140)).save(file)
    rec=PhotoAnalysis(PhotoAsset("a",file,root,"a.jpg"),
                      PhotoDecision("a",auto_keep=False,issues={"DUPLICATE"},
                                    override=True,machine_rank=2,
                                    group_id="g"),status="OK")
    from otis_culling.sources.fingerprints import capture_source_fingerprints
    rec.source_fingerprints = capture_source_fingerprints((file,))
    source_before=file.read_bytes()
    first=MainWindow(data_dir=tmp_path/"app")
    qtbot.addWidget(first)
    first.source_folder=root
    first._analysis_done([rec])
    first.close()
    second=MainWindow(data_dir=tmp_path/"app")
    qtbot.addWidget(second)
    def accept_history(self):
        self.selected_entry=self.current_entry()
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(HistoryDialog,"exec",accept_history)
    def forbidden():
        raise AssertionError("History should restore saved results, not reanalyze")
    monkeypatch.setattr(second,"_refresh_source_preview",forbidden)
    second.open_history()
    assert second.model.rowCount()==1
    restored=second.model.find("a")
    assert restored.decision.is_kept
    assert restored.decision.issues=={"DUPLICATE"}
    assert restored.decision.group_id=="g"
    assert second.analysis_finished
    assert second.progress_bar.value()==100
    assert file.read_bytes()==source_before
    qtbot.waitUntil(lambda:bool(second.model.find("a").thumbnail_png),timeout=20000)
    second.close()


def test_history_reopens_run_settings_without_overwriting_new_global_defaults(qtbot, monkeypatch, tmp_path):
    from dataclasses import replace

    root = tmp_path / "source"
    root.mkdir()
    path = root / "a.jpg"
    Image.new("RGB", (24, 18)).save(path)
    before = path.read_bytes()
    record = PhotoAnalysis(
        PhotoAsset("a", path, root, path.name),
        PhotoDecision("a", override=False),
    )
    window = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(window)
    window.source_folder = root
    window._analysis_done([record])
    saved = replace(window.settings, blur_sensitivity=23, eye_sensitivity=42, keep_policy="COUNT", keep_count=2)
    window._commit_settings(saved, reclassify=True)
    later = replace(saved, blur_sensitivity=88, eye_sensitivity=93, keep_policy="PERCENT")
    assert window.session_store.save_settings(later)
    window.close()

    reopened = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(reopened)
    assert reopened.settings == later

    def choose_latest(dialog):
        dialog.selected_entry = dialog.current_entry()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(HistoryDialog, "exec", choose_latest)
    reopened.open_history()
    try:
        assert reopened.settings == saved
        assert reopened.session_store.load_settings() == later
        assert reopened.model.find("a").decision.override is False
        assert path.read_bytes() == before
    finally:
        qtbot.waitUntil(lambda: not reopened._active_workers(), timeout=10000)
        reopened.close()


def test_legacy_history_requires_analysis_before_loading_current_pixels(qtbot, monkeypatch, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    path = source / "legacy.jpg"
    Image.new("RGB", (80, 60), (80, 110, 140)).save(path)
    before = path.read_bytes()
    record = PhotoAnalysis(
        PhotoAsset("legacy", path, source, path.name),
        PhotoDecision("legacy", override=True, machine_rank=2, group_id="saved"),
    )
    window = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(window)
    window.source_folder = source
    window._analysis_done([record])
    run_id = window._active_catalog_run_id

    def choose(dialog):
        dialog.selected_entry = dialog.current_entry()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(HistoryDialog, "exec", choose)
    window.open_history()
    qtbot.waitUntil(
        lambda: "METRICS_CACHE_STALE_REANALYZE" in window.model.find("legacy").diagnostics,
        timeout=10000,
    )
    displayed = window.model.find("legacy")
    assert not displayed.thumbnail_png and not displayed.face_regions
    assert displayed.decision.override is True and displayed.decision.machine_rank == 2
    saved, = window.session_catalog.load_run(run_id)
    assert saved.decision == displayed.decision
    assert saved.diagnostics == []
    assert path.read_bytes() == before


def test_act050_restart_missing_two_roots_relink_restores_manual_snapshot(qtbot, monkeypatch, tmp_path):
    """The actual History controls restore a saved run without starting inference."""
    from dataclasses import replace
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    jpg, raw = tmp_path / "jpg-old", tmp_path / "raw-old"
    jpg.mkdir()
    raw.mkdir()
    primary, companion = jpg / "same.jpg", raw / "same.CR3"
    Image.new("RGB", (120, 90), (80, 110, 140)).save(primary)
    companion.write_bytes(b"authorized synthetic RAW companion")
    before = (primary.read_bytes(), companion.read_bytes())
    record = PhotoAnalysis(
        PhotoAsset("stable-asset", primary, jpg, primary.name, companions=(companion,)),
        PhotoDecision("stable-asset", auto_keep=False, issues={"DUPLICATE"},
                      machine_rank=2, group_id="saved-group"),
        source_fingerprints=capture_source_fingerprints((primary, companion)),
    )
    first = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(first)
    first.source_folder, first.raw_folder = jpg, raw
    saved_settings = replace(first.settings, blur_sensitivity=23, eye_sensitivity=42,
                             keep_policy="COUNT", keep_count=2)
    first.settings = saved_settings
    first._analysis_done([record])
    first.set_manual_choice("stable-asset", True)
    run_id = first._active_catalog_run_id
    manual_revision = first.model.find("stable-asset").decision.revision
    later_defaults = replace(saved_settings, blur_sensitivity=88)
    assert first.session_store.save_settings(later_defaults)
    first.close()

    moved_jpg, moved_raw = tmp_path / "jpg-new", tmp_path / "raw-new"
    jpg.rename(moved_jpg)
    raw.rename(moved_raw)
    second = MainWindow(data_dir=tmp_path / "app")
    qtbot.addWidget(second)
    second.show()
    warnings = []
    errors = []
    choices = iter((str(moved_jpg), str(moved_raw)))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: next(choices))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1:]))
    monkeypatch.setattr(second, "_refresh_source_preview",
                        lambda: (_ for _ in ()).throw(AssertionError("History must restore its saved snapshot")))

    def drive_history():
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, HistoryDialog)
            assert dialog.selected_missing_source()
            qtbot.mouseClick(dialog.open_button, Qt.MouseButton.LeftButton)
            assert warnings and dialog.selected_entry is None
            assert "không còn truy cập" in warnings[0][1]
            assert dialog.relink_button.isEnabled()
            missing_entry, missing_records, missing_settings = dialog.catalog.load_run_snapshot(run_id)
            assert (missing_entry.source_root, missing_entry.raw_root) == (jpg, raw)
            assert missing_settings == saved_settings
            assert missing_records[0].decision.override is True
            assert missing_records[0].decision.revision == manual_revision
            assert missing_records[0].decision.group_id == "saved-group"
            assert missing_records[0].decision.machine_rank == 2
            assert dialog.isVisible()
            qtbot.mouseClick(dialog.relink_button, Qt.MouseButton.LeftButton)
            assert not dialog.selected_missing_source()
            qtbot.mouseClick(dialog.open_button, Qt.MouseButton.LeftButton)
        except BaseException as exc:
            errors.append(exc)
            if isinstance(dialog, HistoryDialog):
                dialog.reject()

    QTimer.singleShot(0, drive_history)
    second.open_history()
    try:
        if errors:
            raise errors[0]
        assert second._active_catalog_run_id == run_id
        assert second.settings == saved_settings
        assert second.session_store.load_settings() == later_defaults
        restored = second.model.find("stable-asset")
        assert restored.decision.override is True
        assert restored.decision.revision == manual_revision
        assert restored.decision.group_id == "saved-group"
        assert restored.decision.machine_rank == 2
        assert restored.asset.path == moved_jpg / "same.jpg"
        assert restored.asset.companions == (moved_raw / "same.CR3",)
        assert second.analysis_finished
        assert second._analysis_worker is None
        qtbot.waitUntil(lambda: not second._active_workers(), timeout=20000)
        assert ((moved_jpg / "same.jpg").read_bytes(),
                (moved_raw / "same.CR3").read_bytes()) == before
    finally:
        qtbot.waitUntil(lambda: not second._active_workers(), timeout=20000)
        second.close()
