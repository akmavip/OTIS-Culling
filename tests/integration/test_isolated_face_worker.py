"""Native inference failure must not terminate or block the GUI process."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import time

import numpy as np
import psutil
import pytest

MODEL_SHA = "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"


@pytest.fixture
def licensed_face_model(tmp_path):
    from otis_culling.models.bundled import bundled_face_model

    source = bundled_face_model()
    if source is None:
        source = Path(os.environ.get("LOCALAPPDATA", "")) / "OTIS_CULLING/models/face_landmarker.task"
    if not source.is_file():
        pytest.skip("Official Face Landmarker fixture is not installed")
    assert sha256(source.read_bytes()).hexdigest() == MODEL_SHA
    target = tmp_path / "face_landmarker.task"
    shutil.copy2(source, target)
    target.with_name(target.name + ".manifest.json").write_text(json.dumps({
        "model_id": "mediapipe-face-landmarker-float16-v1",
        "sha256": MODEL_SHA, "license": "Apache-2.0",
        "preprocess_version": "mediapipe-rgb-upright-v1",
    }), encoding="utf-8")
    return target


def test_missing_model_abstains_without_starting_a_process(tmp_path):
    from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
    analyzer = IsolatedFaceAnalyzer(tmp_path / "absent.task")
    result = analyzer.analyze(np.zeros((128,128,3), dtype=np.uint8))
    assert result["eye_status"] == "UNAVAILABLE"
    assert result["issues"] == []
    assert analyzer.worker_pid is None
    analyzer.close()


def test_real_native_model_isolated_and_cleanly_reaped(licensed_face_model):
    from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
    analyzer = IsolatedFaceAnalyzer(licensed_face_model)
    try:
        result = analyzer.analyze(np.zeros((128,128,3), dtype=np.uint8))
        pid = analyzer.worker_pid
        assert pid and pid != os.getpid()
        assert result["eye_status"] == "NO_FACE"
        assert result["issues"] == []
        assert result["model_provider"] == "CPU"
        assert analyzer.review_only is True
    finally:
        analyzer.close()
    assert not psutil.pid_exists(pid)


def test_native_child_exit_becomes_unknown_without_restarting(licensed_face_model):
    from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
    analyzer = IsolatedFaceAnalyzer(licensed_face_model)
    try:
        analyzer.analyze(np.zeros((128,128,3), dtype=np.uint8))
        child = psutil.Process(analyzer.worker_pid)
        child.kill()
        child.wait(timeout=5)
        started = time.monotonic()
        result = analyzer.analyze(np.zeros((128,128,3), dtype=np.uint8))
        assert result["eye_status"] == "UNKNOWN"
        assert result["issues"] == []
        assert "MODEL_WORKER_TERMINATED" in result["diagnostics"]
        assert time.monotonic() - started < 3
    finally:
        analyzer.close()


def test_hung_native_child_times_out_and_is_reaped(licensed_face_model):
    from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
    analyzer = IsolatedFaceAnalyzer(licensed_face_model, inference_timeout_s=0.4)
    try:
        analyzer.analyze(np.zeros((64,64,3), dtype=np.uint8))
        pid = analyzer.worker_pid
        child = psutil.Process(pid)
        child.suspend()
        started = time.monotonic()
        result = analyzer.analyze(np.zeros((64,64,3), dtype=np.uint8))
        assert result["eye_status"] == "UNKNOWN"
        assert "MODEL_WORKER_TIMEOUT" in result["diagnostics"]
        assert time.monotonic() - started < 4
        assert not psutil.pid_exists(pid)
    finally:
        analyzer.close()

def test_qt_analysis_worker_uses_child_model_and_preserves_cache_provenance(
    tmp_path, qtbot, monkeypatch, licensed_face_model
):
    from PIL import Image
    from otis_culling.app import AnalysisWorker
    from otis_culling.core import CullingSettings
    source = tmp_path / "photos"
    source.mkdir()
    Image.new("RGB", (128,128), (90,100,110)).save(source / "blank.jpg")
    monkeypatch.setenv("OTIS_CULLING_FACE_LANDMARKER", str(licensed_face_model))
    worker = AnalysisWorker(source, CullingSettings(duplicate_sensitivity=0))
    try:
        with qtbot.waitSignal(worker.completed, timeout=30000) as completed:
            worker.start()
        assert worker.wait(3000)
        record = completed.args[0][0]
        assert record.eye_status == "NO_FACE"
        evidence = getattr(record, "face_evidence", {})
        assert evidence.get("worker_pid") != os.getpid()
        assert isinstance(evidence.get("worker_pid"), int)
        assert evidence.get("model_sha256") == MODEL_SHA
        assert evidence.get("review_only") is True
        assert record.decision.is_kept
        from otis_culling.storage.session_catalog import SessionCatalog
        catalog = SessionCatalog(tmp_path / "catalog.sqlite3")
        entry = catalog.record_run(source, None, source_mode="JPG_ONLY", records=[record])
        restored = catalog.load_run(entry.run_id)[0]
        assert restored.face_evidence == record.face_evidence
        assert not psutil.pid_exists(evidence["worker_pid"])
        catalog.connection.close()
    finally:
        worker.requestInterruption()
        worker.wait(5000)

@pytest.mark.parametrize("suspend_worker", [False, True], ids=["cooperative", "unresponsive"])
def test_cancel_sent_native_frame_closes_worker_with_bounded_fallback(licensed_face_model, suspend_worker):
    from otis_culling.models.isolated_face import IsolatedFaceAnalyzer

    analyzer = IsolatedFaceAnalyzer(licensed_face_model)
    frame = np.zeros((128, 128, 3), dtype=np.uint8)
    try:
        assert analyzer.analyze(frame)["model_provider"] == "CPU"
        process = analyzer._process
        child = psutil.Process(process.pid)
        if suspend_worker:
            child.suspend()

        checks = iter((False, True))
        # Let analyze send one more frame, then cancel while waiting for its reply.
        analyzer.should_cancel = lambda: next(checks)
        start = time.monotonic()
        result = analyzer.analyze(frame)
        assert result["diagnostics"] == ["MODEL_WORKER_CANCELLED"]
        assert time.monotonic() - start < 4.0
        assert process.exitcode is not None
        assert not child.is_running()
        if suspend_worker:
            assert process.exitcode != 0
        else:
            assert process.exitcode == 0
    finally:
        analyzer.close()
