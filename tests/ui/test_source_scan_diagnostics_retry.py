"""CM13/C32: scanner I/O diagnostics survive real Qt preview and explicit retry."""
from dataclasses import asdict
import errno
from hashlib import sha256
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QItemSelectionModel, QTimer, Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel

from otis_culling.app import MainWindow
from otis_culling.desktop.errors_page import ErrorDialog


@pytest.fixture(params=("single_root", "two_roots"))
def denied_scan(qtbot, monkeypatch, tmp_path, request):
    from otis_culling.models import isolated_face
    from otis_culling.sources import scanner

    class ReviewOnlyProvider:
        review_only = True
        model_diagnostic = None

        def __init__(self, face, blink, settings, *, should_cancel):
            self.should_cancel = should_cancel

        def analyze(self, rgb):
            return {"eye_status": "UNKNOWN", "face_count": 0, "face_regions": [],
                    "issues": [], "diagnostics": []}

        def close(self):
            pass

    monkeypatch.setattr(isolated_face, "IsolatedFaceAnalyzer", ReviewOnlyProvider)
    for name in ("OTIS_CULLING_FACE_LANDMARKER", "OTIS_CULLING_BLINKCNN", "OTIS_CULLING_ENABLE_FACE_RESEARCH"):
        monkeypatch.delenv(name, raising=False)
    jpg = tmp_path / "private-customer-jpg"
    raw = tmp_path / "private-customer-raw"
    denied = jpg / "private-customer-denied"
    denied.mkdir(parents=True)
    raw.mkdir()
    good, broken, recovered = jpg / "good.jpg", jpg / "corrupt.jpg", denied / "recovered.jpg"
    Image.new("RGB", (96, 80), (110, 130, 150)).save(good)
    broken.write_bytes(b"not a JPEG: fixture data")
    Image.new("RGB", (96, 80), (150, 110, 130)).save(recovered)
    paths = (good, broken, recovered)
    original_hashes = {path: sha256(path.read_bytes()).hexdigest() for path in paths}
    access = {"denied": True}
    real_scandir = scanner.os.scandir

    def scandir(path):
        if access["denied"] and not isinstance(path, int) and Path(path) == denied:
            raise PermissionError(errno.EACCES, "fixture access denied", str(denied))
        return real_scandir(path)

    monkeypatch.setattr(scanner.os, "scandir", scandir)
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.show()
    # Exercise both real scan paths; only the inaccessible child is simulated.
    window.source_folder = jpg
    window.raw_folder = raw if request.param == "two_roots" else None
    window._refresh_source_preview()
    qtbot.waitUntil(lambda: window.preview_complete and not window._active_workers(), timeout=10000)
    assert {record.asset.path for record in window.model.analyses} == {good, broken}
    state = {"window": window, "access": access, "paths": paths, "good": good,
             "recovered": recovered, "hashes": original_hashes, "tmp": tmp_path}
    # qtbot owns window closure; all transitions below wait for workers to finish.
    return state


def analyze(qtbot, window):
    qtbot.mouseClick(window.analyze_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: window.analysis_finished and not window._active_workers(), timeout=10000)
    assert window._active_catalog_run_id is not None


def use_error_dialog(qtbot, window, action):
    observed = {}

    def interact():
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, ErrorDialog)
            observed["value"] = action(dialog)
        except BaseException as error:
            observed["error"] = error
        finally:
            if isinstance(dialog, ErrorDialog):
                dialog.reject()

    QTimer.singleShot(0, interact)
    qtbot.mouseClick(window.errors_button, Qt.MouseButton.LeftButton)
    if "error" in observed:
        raise observed["error"]
    return observed["value"]


def retry_scan(qtbot, state):
    window = state["window"]
    prior_run = window._active_catalog_run_id
    state["access"]["denied"] = False

    def retry(dialog):
        enabled = dialog.retry_button.isEnabled()
        qtbot.mouseClick(dialog.retry_button, Qt.MouseButton.LeftButton)
        return enabled

    assert use_error_dialog(qtbot, window, retry)
    qtbot.waitUntil(
        lambda: window.analysis_finished and not window._active_workers()
        and window._active_catalog_run_id not in (None, prior_run),
        timeout=10000,
    )


def assert_originals_unchanged(state):
    assert {path: sha256(path.read_bytes()).hexdigest() for path in state["paths"]} == state["hashes"]


def test_scan_io_and_unreadable_codes_reach_visible_error_dialog_and_redacted_exports(
        qtbot, monkeypatch, denied_scan):
    state = denied_scan
    window = state["window"]
    analyze(qtbot, window)
    outputs = [state["tmp"] / "scan-errors.json", state["tmp"] / "scan-errors.csv"]

    def export(dialog):
        visible_text = dialog.detail_text.toPlainText()
        labels = " ".join(label.text() for label in dialog.findChildren(QLabel))
        for output in outputs:
            selected = "JSON (*.json)" if output.suffix == ".json" else "CSV (*.csv)"
            monkeypatch.setattr(QFileDialog, "getSaveFileName",
                                lambda *args, p=output, f=selected: (str(p), f))
            qtbot.mouseClick(dialog.export_button, Qt.MouseButton.LeftButton)
        return visible_text, labels

    visible, labels = use_error_dialog(qtbot, window, export)
    assert "SOURCE_SCAN_IO" in visible
    assert "IMAGE_READ_FAILED" in visible or "IMAGE_UNREADABLE" in visible
    assert "thư mục" in (visible + " " + labels).casefold()
    for output in outputs:
        payload = output.read_text(encoding="utf-8-sig")
        assert "SOURCE_SCAN_IO" in payload
        assert "IMAGE_READ_FAILED" in payload or "IMAGE_UNREADABLE" in payload
        assert "private-customer" not in payload
        assert "not a JPEG: fixture data" not in payload
    assert_originals_unchanged(state)


def test_explicit_scan_retry_discovers_and_analyzes_previously_denied_photo(qtbot, denied_scan):
    state = denied_scan
    window = state["window"]
    analyze(qtbot, window)
    retry_scan(qtbot, state)
    found = next((record for record in window.model.analyses
                  if record.asset.path == state["recovered"]), None)
    assert found is not None, "Retry reused the incomplete asset list instead of rescanning"
    assert found.status == "OK" and found.sharpness is not None
    assert found.source_fingerprints
    report = use_error_dialog(qtbot, window, lambda dialog: dialog.detail_text.toPlainText())
    assert "SOURCE_SCAN_IO" not in report
    assert "IMAGE_READ_FAILED" in report or "IMAGE_UNREADABLE" in report
    assert_originals_unchanged(state)


def test_rescan_retry_preserves_manual_choice_and_previous_run_history(qtbot, denied_scan):
    state = denied_scan
    window = state["window"]
    analyze(qtbot, window)
    good = next(record for record in window.model.analyses if record.asset.path == state["good"])
    for row in range(window.model.rowCount()):
        index = window.model.index(row, 0)
        if window.model.get(index).asset.asset_id == good.asset.asset_id:
            window.grid.selectionModel().select(index, QItemSelectionModel.SelectionFlag.ClearAndSelect)
            break
    qtbot.mouseClick(window.batch_reject_btn, Qt.MouseButton.LeftButton)
    assert window.model.find(good.asset.asset_id).decision.override is False
    old_run = window._active_catalog_run_id
    _, saved, settings = window.session_catalog.load_run_snapshot(old_run)
    old_decisions = {r.asset.asset_id: asdict(r.decision) for r in saved}
    old_settings = asdict(settings)
    retry_scan(qtbot, state)
    restored = window.model.find(good.asset.asset_id)
    assert restored is not None and restored.decision.override is False
    _, historical, settings_after = window.session_catalog.load_run_snapshot(old_run)
    assert {r.asset.asset_id: asdict(r.decision) for r in historical} == old_decisions
    assert asdict(settings_after) == old_settings
    assert any(entry.run_id == old_run for entry in window.session_catalog.list_runs())
    assert window.review_history.can_undo(run_id=old_run)
    assert state["recovered"] in {r.asset.path for r in window.model.analyses}
    assert_originals_unchanged(state)
