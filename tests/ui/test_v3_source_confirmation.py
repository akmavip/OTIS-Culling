from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from PIL import Image
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from otis_culling.app import MainWindow
from otis_culling.culling import merge_review
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.models import health, isolated_face
from otis_culling.sources.scanner import SourceScanner


class NoFaces:
    def __init__(self, *args, **kwargs):
        pass

    def analyze(self, rgb):
        return {"eye_status": "NO_FACE", "face_count": 0, "issues": []}

    def close(self):
        pass


def setup(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(isolated_face, "IsolatedFaceAnalyzer", NoFaces)
    w = MainWindow(tmp_path / "state", workflow_version=3)
    qtbot.addWidget(w)
    jpg, raw = tmp_path / "album", tmp_path / "raw"
    jpg.mkdir()
    raw.mkdir()
    Image.new("RGB", (96, 80), (80, 100, 10)).save(jpg / "a.jpg")
    (raw / "a.xmp").write_text("metadata")
    w.show()
    return w, jpg, raw


def test_separate_source_confirmation_once_cancel_and_history(qtbot, tmp_path, monkeypatch):
    w, jpg, raw = setup(qtbot, tmp_path, monkeypatch)
    Image.new("RGB", (96, 80), (15, 15, 15)).save(jpg / "b.jpg")
    paths = (jpg / "a.jpg", jpg / "b.jpg", raw / "a.xmp")
    source_before = capture_source_fingerprints(paths)
    calls = []

    def analyze(self, rgb):
        calls.append(rgb.shape)
        return {"eye_status": "UNKNOWN", "face_count": 0, "issues": []}

    monkeypatch.setattr(NoFaces, "analyze", analyze)
    monkeypatch.setattr(health, "check_model_health", lambda settings, *, probe: [])
    configure = w.profiles.configure_run
    monkeypatch.setattr(
        w.profiles, "configure_run",
        lambda settings: replace(configure(settings), dark_warning_enabled=False),
    )
    w.mode.setCurrentIndex(2)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: "")
    w._browse()
    assert w._analysis_worker is None
    w.path_entry.setText(str(jpg))
    w.path_entry.returnPressed.emit()
    assert w._analysis_worker is None and not w._active_catalog_run_id
    w._browse_raw()
    assert w._analysis_worker is None
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(raw))
    w._browse_raw()
    assert w._analysis_worker is None and w._preview_worker is None
    assert w.analyze_button.isEnabled()
    w.analyze_button.click()
    worker = w._analysis_worker
    assert worker is not None
    w.analyze_button.click()
    w.start_analysis()
    assert w._analysis_worker is worker
    qtbot.waitUntil(lambda: w.analysis_finished and not w._active_workers(), timeout=20000)
    entry, = w.session_catalog.list_runs()
    primary, donor = sorted(w.model.analyses, key=lambda row: row.asset.path.name)
    assert primary.asset.companions == (raw / "a.xmp",)
    assert w.set_manual_choice(primary.asset.asset_id, False) == 1
    # A previously pinned donor is stored independently of any face assignment.
    donor.quality_evidence.update({merge_review.EXTERNAL: True, merge_review.PROTECT: True})
    prior_revision = donor.decision.revision
    donor.decision.revision += 1
    w.session_catalog.update_decisions(entry.run_id, [donor],
                                       expected_revisions={donor.asset.asset_id: prior_revision},
                                       persist_analysis=True)
    generation = w._live_generation
    w.reopen_history_entry(entry)
    qtbot.waitUntil(lambda: not w._history_loading and not w._active_workers(), timeout=10000)
    assert [row.run_id for row in w.session_catalog.list_runs()] == [entry.run_id]
    assert w._live_generation == generation + 1 and w._history_active
    assert w.rescan_button.isVisible() and w.rescan_button.isEnabled()
    saved_before = {r.asset.asset_id: r for r in w.session_catalog.load_run(entry.run_id)}
    assert saved_before[donor.asset.asset_id].quality_evidence['exposure']['low_luma_fraction'] >= .85
    assert "DARK_IMAGE" not in saved_before[donor.asset.asset_id].decision.issues
    _, _, previous_settings = w.session_catalog.load_run_snapshot(entry.run_id)
    assert not previous_settings.dark_warning_enabled

    inference_before = tuple(calls)
    assert inference_before
    monkeypatch.setattr(
        w.profiles, "configure_run",
        lambda settings: replace(configure(settings), dark_warning_enabled=True),
    )
    w.rescan_button.click()
    assert w.analysis_finished and w._active_catalog_run_id == entry.run_id
    assert [row.run_id for row in w.session_catalog.list_runs()] == [entry.run_id]
    assert tuple(calls) == inference_before
    _, records, settings = w.session_catalog.load_run_snapshot(entry.run_id)
    saved = {r.asset.asset_id: r for r in records}
    assert settings.dark_warning_enabled
    assert "DARK_IMAGE" in saved[donor.asset.asset_id].decision.issues
    assert saved[primary.asset.asset_id].decision.override is False
    assert saved[primary.asset.asset_id].asset.companions == (raw / "a.xmp",)
    assert saved[donor.asset.asset_id].quality_evidence[merge_review.PROTECT] is True
    assert saved[donor.asset.asset_id].quality_evidence[merge_review.EXTERNAL] is True
    for asset_id, row in saved.items():
        assert row.decision.revision == saved_before[asset_id].decision.revision + 1
        assert row.source_fingerprints == saved_before[asset_id].source_fingerprints
    assert capture_source_fingerprints(paths) == source_before


def test_invalid_saved_family_refuses_refilter_and_reanalyzes(qtbot, tmp_path, monkeypatch):
    w, jpg, raw = setup(qtbot, tmp_path, monkeypatch)
    calls = []

    def analyze(self, rgb):
        calls.append(rgb.shape)
        return {"eye_status": "UNKNOWN", "face_count": 0, "issues": []}

    monkeypatch.setattr(NoFaces, "analyze", analyze)
    w.mode.setCurrentIndex(2)
    w.set_source_folder(jpg)
    w.set_raw_folder(raw)
    w.analyze_button.click()
    qtbot.waitUntil(lambda: w.analysis_finished and not w._active_workers(), timeout=20000)
    run_id = w._active_catalog_run_id
    [before] = w.session_catalog.load_run(run_id)
    paths = (jpg / "a.jpg", raw / "a.xmp")
    paths[1].write_text("revision", encoding="utf-8")
    edited_fixture = capture_source_fingerprints(paths)
    inference_before = tuple(calls)

    assert w.refilter_saved_run() is False
    assert w._active_catalog_run_id == run_id
    assert tuple(calls) == inference_before
    [unchanged] = w.session_catalog.load_run(run_id)
    assert unchanged.source_fingerprints == before.source_fingerprints
    assert unchanged.quality_evidence == before.quality_evidence
    assert unchanged.decision == before.decision

    w.rescan_button.click()
    qtbot.waitUntil(lambda: w.analysis_finished and not w._active_workers(), timeout=20000)
    assert w._active_catalog_run_id != run_id
    assert {r.run_id for r in w.session_catalog.list_runs()} == {run_id, w._active_catalog_run_id}
    assert len(calls) > len(inference_before)
    [updated] = w.session_catalog.load_run(w._active_catalog_run_id)
    assert updated.source_fingerprints == edited_fixture
    assert capture_source_fingerprints(paths) == edited_fixture


@pytest.mark.parametrize("failure", ["cancel", "catalog"])
def test_refilter_cancel_or_catalog_failure_keeps_active_run(qtbot, tmp_path, monkeypatch, failure):
    import sqlite3
    from otis_culling.desktop.evidence_validation_dialog import EvidenceValidationDialog

    w, jpg, raw = setup(qtbot, tmp_path, monkeypatch)
    monkeypatch.setattr(NoFaces, "analyze",
                        lambda self, rgb: {"eye_status": "UNKNOWN", "face_count": 0, "issues": []})
    monkeypatch.setattr(health, "check_model_health", lambda settings, *, probe: [])
    w.set_source_folder(jpg)
    w.analyze_button.click()
    qtbot.waitUntil(lambda: w.analysis_finished and not w._active_workers(), timeout=20000)
    run_id = w._active_catalog_run_id
    [before] = w.session_catalog.load_run(run_id)
    started = []
    monkeypatch.setattr(w, "start_analysis", lambda: started.append(True))

    if failure == "cancel":
        def cancel_dialog():
            dialog = next(widget for widget in QApplication.topLevelWidgets()
                          if isinstance(widget, EvidenceValidationDialog) and widget.isVisible())
            dialog.cancel_button.click()

        QTimer.singleShot(0, cancel_dialog)
    else:
        original = w.session_catalog.update_decisions

        def fail_after_write(*args, **kwargs):
            original(*args, **kwargs)
            raise sqlite3.OperationalError("test rollback")

        monkeypatch.setattr(w.session_catalog, "update_decisions", fail_after_write)
    w.rescan_button.click()
    assert started == []
    assert w.analysis_finished and w._active_catalog_run_id == run_id
    [saved] = w.session_catalog.load_run(run_id)
    assert saved.decision == before.decision
    assert saved.quality_evidence == before.quality_evidence


def test_missing_required_model_refuses_refilter_without_a_probe(qtbot, tmp_path, monkeypatch):
    w, jpg, raw = setup(qtbot, tmp_path, monkeypatch)
    monkeypatch.setattr(NoFaces, "analyze",
                        lambda self, rgb: {"eye_status": "UNKNOWN", "face_count": 0, "issues": []})
    w.set_source_folder(jpg)
    w.analyze_button.click()
    qtbot.waitUntil(lambda: w.analysis_finished and not w._active_workers(), timeout=20000)
    run_id = w._active_catalog_run_id
    probes = []

    def missing_hand(settings, *, probe):
        probes.append(probe)
        return [{"name": "hand", "status": "MISSING", "required": True}]

    monkeypatch.setattr(health, "check_model_health", missing_hand)
    [before] = w.session_catalog.load_run(run_id)
    assert w.refilter_saved_run() is False
    assert probes == [False]
    assert w._active_catalog_run_id == run_id
    [saved] = w.session_catalog.load_run(run_id)
    assert saved.decision == before.decision
    assert saved.quality_evidence == before.quality_evidence


def test_review_before_manifest_and_next_source_does_not_interrupt(qtbot, tmp_path, monkeypatch):
    w, jpg, raw = setup(qtbot, tmp_path, monkeypatch)
    ready, release = Event(), Event()
    original = SourceScanner.scan
    def gated(self, roots, options, cancel=None, **kwargs):
        report = original(self, roots, options, cancel, **kwargs)
        if roots.jpg_root and roots.jpg_root.path == jpg:
            ready.set()
            while not release.wait(.025) and not cancel.is_cancelled():
                pass
        return report
    monkeypatch.setattr(SourceScanner, "scan", gated)
    # "Duyệt ngay" now opens only settled photos that need review; make the sample photo one.
    monkeypatch.setattr("otis_culling.app.needs_review", lambda record: True)
    monkeypatch.setattr("otis_culling.desktop.review_order.needs_review", lambda record: True)
    try:
        w.set_source_folder(jpg)
        w.start_analysis()
        qtbot.waitUntil(lambda: ready.is_set() and w.review_now_button.isEnabled(), timeout=10000)
        assert not w.preview_complete
        asset_id = w.model.analyses[0].asset.asset_id
        opened = []
        monkeypatch.setattr(w, "open_photo", opened.append)
        w.review_now_button.click()
        assert opened == [asset_id]
        w.set_manual_choice(asset_id, False)
        release.set()
        qtbot.waitUntil(lambda: w.analysis_finished, timeout=15000)
        assert w.model.find(asset_id).decision.override is False
        assert w.session_catalog.load_run_snapshot(w._active_catalog_run_id)[1][0].decision.override is False
        ready.clear()
        release.clear()
        w.set_source_folder(jpg)
        w.start_analysis()
        qtbot.waitUntil(lambda: ready.is_set() and w.live_analyzed_count == 1, timeout=10000)
        second = tmp_path / "replacement"
        second.mkdir()
        Image.new("RGB", (63, 63)).save(second / "b.jpg")
        worker = w._analysis_worker
        w.mode.setCurrentIndex(1)
        w.set_raw_folder(raw)
        assert w.settings.source_mode == "JPG_PLUS_RAW"
        w.mode.setCurrentIndex(0)
        w.set_source_folder(second)
        assert w.path_entry.text() == str(second)
        assert w._analysis_worker is worker and w.source_folder == jpg
        assert not worker.isInterruptionRequested()
        assert not w.analyze_button.isEnabled()
        release.set()
        qtbot.waitUntil(lambda: w.analysis_finished and w.analyze_button.isEnabled(), timeout=15000)
        assert [r.asset.path for r in w.model.analyses] == [jpg / "a.jpg"]
        assert len(w.session_catalog.list_runs()) == 2
        assert w.analyze_button.isVisible() and w.rescan_button.isHidden()
        w.analyze_button.click()
        qtbot.waitUntil(lambda: w.analysis_finished, timeout=15000)
        assert [r.asset.path for r in w.model.analyses] == [second / "b.jpg"]
        assert len(w.session_catalog.list_runs()) == 3
    finally:
        release.set()


def test_tree_single_click_selects_and_double_click_only_expands(qtbot, tmp_path, monkeypatch):
    w, jpg, raw = setup(qtbot, tmp_path, monkeypatch)
    child = jpg / "child"
    child.mkdir()
    w.tree.setRootIndex(w.folder_model.setRootPath(str(tmp_path)))
    qtbot.waitUntil(lambda: w.folder_model.rowCount(w.tree.rootIndex()) >= 3)
    # The filesystem model sorts asynchronously after adding the initial rows.
    qtbot.waitUntil(lambda: w.folder_model.index(0, 0, w.tree.rootIndex()).data() == jpg.name)
    branch = w.folder_model.index(str(jpg))
    leaf = w.folder_model.index(str(raw))

    def point(index):
        qtbot.waitUntil(lambda: w.tree.indexAt(w.tree.visualRect(index).center()) == index)
        return w.tree.visualRect(index).center()

    def double_click(index):
        pos = point(index)
        qtbot.mouseClick(w.tree.viewport(), Qt.MouseButton.LeftButton, pos=pos)
        QTest.mouseDClick(w.tree.viewport(), Qt.MouseButton.LeftButton, pos=pos)
        QTest.mouseRelease(w.tree.viewport(), Qt.MouseButton.LeftButton, pos=pos)
        qtbot.wait(QApplication.doubleClickInterval() + 50)
        assert w.path_entry.text() == ""
        assert w._analysis_worker is None and w._preview_worker is None

    double_click(branch)
    assert w.tree.isExpanded(branch)
    double_click(leaf)
    rect = w.tree.visualRect(branch)
    arrow = rect.center()
    arrow.setX(rect.left() - w.tree.indentation() // 2)
    qtbot.mouseClick(w.tree.viewport(), Qt.MouseButton.LeftButton, pos=arrow)
    qtbot.wait(QApplication.doubleClickInterval() + 50)
    assert not w.tree.isExpanded(branch) and w.path_entry.text() == ""
    qtbot.mouseClick(w.tree.viewport(), Qt.MouseButton.LeftButton, pos=point(branch))
    qtbot.waitUntil(lambda: w.path_entry.text() == str(jpg))
    assert w._analysis_worker is None and w._preview_worker is None
    assert w.analyze_button.isEnabled()


def test_pinned_browse_empty_and_inaccessible_sources_wait_for_analyze(qtbot, tmp_path, monkeypatch):
    w, jpg, raw = setup(qtbot, tmp_path, monkeypatch)
    w.set_source_folder(jpg)
    folders = w.otis_actions.folders
    folders.toggle_pin()
    w.back_to_home()
    folders.set_tab(True)
    folders.select(folders.results.item(0))
    assert w.path_entry.text() == str(jpg)
    assert w._analysis_worker is None and w._preview_worker is None

    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(empty))
    w.browse_button.click()
    assert w.path_entry.text() == str(empty)
    assert w._analysis_worker is None and w._preview_worker is None
    w.analyze_button.click()
    qtbot.waitUntil(lambda: "Không tìm thấy ảnh" in w.status_label.text(), timeout=10000)
    assert not w.analysis_finished
    assert not w.session_catalog.list_runs()

    worker = w._analysis_worker
    w.set_source_folder(jpg)
    original = w._validated_source

    def unreadable(path):
        if path == jpg:
            raise PermissionError(path)
        return original(path)

    monkeypatch.setattr(w, "_validated_source", unreadable)
    w.analyze_button.click()
    assert w._analysis_worker is worker
    assert "Không truy cập" in w.status_label.text()
    assert w.source_folder == empty


def test_legacy_history_without_snapshots_waits_for_analyze(qtbot, tmp_path, monkeypatch):
    w, jpg, raw = setup(qtbot, tmp_path, monkeypatch)
    entry = w.session_catalog.record_run(jpg, None, source_mode="JPG_PLUS_RAW", records=[])
    w.reopen_history_entry(entry)
    qtbot.waitUntil(lambda: not w._history_loading and not w._active_workers(), timeout=10000)
    assert w._analysis_worker is None and w._preview_worker is None
    assert w.path_entry.text() == str(jpg)
    assert w.analyze_button.isEnabled()
    w.analyze_button.click()
    qtbot.waitUntil(lambda: w.analysis_finished, timeout=10000)
    assert len(w.session_catalog.list_runs()) == 2



def test_retry_keeps_failed_run_settings_after_next_selection_changes(qtbot, tmp_path, monkeypatch):
    from otis_culling.app import AnalysisWorker

    w, jpg, raw = setup(qtbot, tmp_path, monkeypatch)
    attempts = []

    def simulated_run(worker):
        attempts.append((worker.source_roots, worker.settings, worker.resume_cached, worker.cpu_fallback))
        worker._failure_message = "Synthetic analysis failure"

    monkeypatch.setattr(AnalysisWorker, "run", simulated_run)
    w.set_source_folder(jpg)
    w.profiles.store.set_personal_enabled(True)
    w.profiles.mode_box.setCurrentIndex(w.profiles.mode_box.findData("less_review"))
    w.analyze_button.click()
    qtbot.waitUntil(lambda: w._resume_available and not w._active_workers())
    w._error_box.accept()
    first_roots, first_settings, _, _ = attempts[0]

    w.profiles.mode_box.setCurrentIndex(w.profiles.mode_box.findData("automatic"))
    w.mode.setCurrentIndex(1)
    w.set_raw_folder(raw)
    assert w.profiles.snapshot()["mode"] == "automatic"
    w.resume_button.click()
    qtbot.waitUntil(lambda: len(attempts) == 2 and w._resume_available and not w._active_workers())
    w._error_box.accept()
    assert attempts[1] == (first_roots, first_settings, True, True)

    w.analyze_button.click()
    qtbot.waitUntil(lambda: len(attempts) == 3 and w._resume_available and not w._active_workers())
    w._error_box.accept()
    roots, settings, resumed, fallback = attempts[2]
    assert roots == (None, raw)
    assert settings.source_mode == "RAW_ONLY"
    assert settings.decision_policy["mode"] == "automatic"
    assert not resumed and not fallback
