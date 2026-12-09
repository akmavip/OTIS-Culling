"""Actual GUI retry, restart and scoring-time group overflow."""
from threading import Event
import time
from PIL import Image
from PySide6.QtCore import Qt

from otis_culling.app import MainWindow
from otis_culling.desktop.errors_page import ErrorDialog


def prepare(qtbot, tmp_path, monkeypatch, count=3, behavior="failure"):
    from otis_culling.models import isolated_face
    instances = []
    release = Event()

    class Provider:
        review_only = True
        model_diagnostic = None

        def __init__(self, face, blink, settings, *, should_cancel):
            self.index = len(instances)
            self.calls = 0
            self.should_cancel = should_cancel
            self.face_path = face
            instances.append(self)

        def analyze(self, rgb):
            self.calls += 1
            if self.index == 0 and (
                    (behavior == "cancel" and self.calls == 2)
                    or (behavior == "groups" and self.calls == 6)):
                while not release.wait(.005) and not self.should_cancel():
                    pass
            diagnostics = (["MODEL_WORKER_TIMEOUT"]
                           if behavior == "failure" and self.index == 0 and self.calls == 1 else [])
            return {"eye_status": "UNKNOWN", "face_count": 0, "face_regions": [],
                    "issues": [], "diagnostics": diagnostics}

        def close(self):
            pass

    monkeypatch.setattr(isolated_face, "IsolatedFaceAnalyzer", Provider)
    for variable in ("OTIS_CULLING_FACE_LANDMARKER", "OTIS_CULLING_BLINKCNN", "OTIS_CULLING_ENABLE_FACE_RESEARCH"):
        monkeypatch.delenv(variable, raising=False)
    source = tmp_path / "source"
    source.mkdir()
    for i in range(count):
        Image.new("RGB", (96, 80), (120, 100, 140)).save(source / f"{i}.jpg")
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.show()
    window.set_source_folder(source)
    qtbot.waitUntil(lambda: window.preview_complete, timeout=10000)
    for asset in window._preview_assets:
        asset.captured_at = 1000.0
    return window, source, instances, release


def test_error_retry_uses_new_cpu_provider_only_for_failed_assets_and_keeps_manual(
        qtbot, tmp_path, monkeypatch):
    window, source, instances, release = prepare(qtbot, tmp_path, monkeypatch)
    window.start_analysis()
    qtbot.waitUntil(lambda: window.analysis_finished, timeout=10000)
    failed = window.model.analyses[0].asset.asset_id
    manual = window.model.analyses[1].asset.asset_id
    window._record_review([window.model.find(manual)], False)

    def choose_retry(dialog):
        assert failed in dialog.details["affected_assets"]
        assert dialog.retry_button.isEnabled()
        qtbot.mouseClick(dialog.retry_button, Qt.MouseButton.LeftButton)
        return dialog.DialogCode.Accepted

    monkeypatch.setattr(ErrorDialog, "exec", choose_retry)
    window.open_errors()
    qtbot.waitUntil(lambda: len(instances) == 2 and window.analysis_finished, timeout=10000)
    assert instances[1].calls == 1
    assert window.model.find(manual).decision.override is False
    assert all("MODEL_WORKER_TIMEOUT" not in row.diagnostics for row in window.model.analyses)


def test_cancel_restart_can_resume_committed_partial_metrics(qtbot, tmp_path, monkeypatch):
    window, source, instances, release = prepare(qtbot, tmp_path, monkeypatch, behavior="cancel")
    window.start_analysis()
    try:
        qtbot.waitUntil(lambda: window.live_analyzed_count == 1, timeout=10000)
        window.cancel_analysis()
        qtbot.waitUntil(lambda: not window._analysis_worker.isRunning(), timeout=10000)
        qtbot.waitUntil(lambda: window.resume_button.isEnabled(), timeout=3000)
        assert not window.analysis_finished
        assert (tmp_path / "state" / "analysis-checkpoints.db").is_file()
        window.close()

        reopened = MainWindow(data_dir=tmp_path / "state")
        qtbot.addWidget(reopened)
        reopened.set_source_folder(source)
        qtbot.waitUntil(lambda: reopened.preview_complete, timeout=10000)
        reopened.retry_analysis()
        qtbot.waitUntil(lambda: reopened.analysis_finished, timeout=10000)
        assert len(reopened.model.analyses) == 3
        assert instances[1].calls == 2
    finally:
        release.set()
        if window._analysis_worker.isRunning():
            window.cancel_analysis()
            window._analysis_worker.wait(5000)


def test_live_duplicate_overflow_works_before_worker_finishes(qtbot, tmp_path, monkeypatch):
    window, source, instances, release = prepare(
        qtbot, tmp_path, monkeypatch, count=8, behavior="groups")
    window.start_analysis()
    try:
        window.live_lanes.select_lane("DUPLICATE")
        qtbot.waitUntil(lambda: window.live_lanes.overflow_button.isEnabled(), timeout=5000)
        assert window._analysis_worker.isRunning()
        assert len(window.live_lanes.visible_asset_ids()) == 4
        qtbot.mouseClick(window.live_lanes.overflow_button, Qt.MouseButton.LeftButton)
        assert len(window.live_lanes.visible_asset_ids()) == 5
        assert not window.analysis_finished
    finally:
        release.set()
        qtbot.waitUntil(lambda: not window._analysis_worker.isRunning(), timeout=10000)

def _stub_authorized_manifest(monkeypatch):
    from types import SimpleNamespace
    from otis_culling.models import manifest

    def verified(path):
        return SimpleNamespace(
            approved=True, manifest=SimpleNamespace(
                sha256=path.name, preprocess_version="fixture-v1"))
    monkeypatch.setattr(manifest, "verify_model_manifest", verified)


def test_cpu_retry_preserves_successful_original_provider_metrics(qtbot, tmp_path, monkeypatch):
    from otis_culling import face
    window, source, instances, release = prepare(qtbot, tmp_path, monkeypatch)
    custom = tmp_path / "licensed-custom-fixture.task"
    _stub_authorized_manifest(monkeypatch)
    monkeypatch.setattr(face, "default_model_paths", lambda: (custom, None))
    window.start_analysis()
    qtbot.waitUntil(lambda: window.analysis_finished, timeout=10000)
    window.retry_analysis()
    qtbot.waitUntil(lambda: len(instances) == 2 and window.analysis_finished, timeout=10000)
    assert instances[0].face_path == custom
    assert instances[1].face_path != custom
    assert instances[1].calls == 1


def test_changed_blink_model_invalidates_successful_eye_metrics(qtbot, tmp_path, monkeypatch):
    from otis_culling import face
    from otis_culling.models.bundled import bundled_face_model
    window, source, instances, release = prepare(qtbot, tmp_path, monkeypatch)
    face_path = bundled_face_model()
    blink = [tmp_path / "eye-a.onnx"]
    _stub_authorized_manifest(monkeypatch)
    monkeypatch.setattr(face, "default_model_paths", lambda: (face_path, blink[0]))
    window.start_analysis()
    qtbot.waitUntil(lambda: window.analysis_finished, timeout=10000)
    blink[0] = tmp_path / "eye-b.onnx"
    window.retry_analysis()
    qtbot.waitUntil(lambda: len(instances) == 2 and window.analysis_finished, timeout=10000)
    assert instances[1].calls == 3


def test_missing_verified_cpu_fallback_does_not_claim_retry_success(qtbot, tmp_path, monkeypatch):
    from otis_culling.models import bundled
    window, source, instances, release = prepare(qtbot, tmp_path, monkeypatch)
    window.start_analysis()
    qtbot.waitUntil(lambda: window.analysis_finished, timeout=10000)
    monkeypatch.setattr(bundled, "bundled_face_model", lambda: None)
    window.retry_analysis()
    qtbot.waitUntil(lambda: window.analysis_finished or window.last_error is not None, timeout=10000)
    assert not window.analysis_finished
    assert "CPU_FALLBACK_UNAVAILABLE" in window.last_error
    assert len(window.session_catalog.list_runs()) == 1
