from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sys

import pytest

from otis_culling.core import CullingSettings
from otis_culling.models import bundled, health, pilot_assets, variant_landmarks, face_parsing


@pytest.fixture
def installed(tmp_path, monkeypatch):
    root = tmp_path / "models"
    root.mkdir()
    monkeypatch.setenv("OTIS_CULLING_MODELS", str(root))
    monkeypatch.delenv("OTIS_CULLING_GROUP_MODE", raising=False)
    for kind, (name, _) in list(pilot_assets.REFERENCE_FILES.items()):
        data = kind.encode()
        (root / name).write_bytes(data)
        monkeypatch.setitem(pilot_assets.REFERENCE_FILES, kind, (name, sha256(data).hexdigest()))
    for name in list(variant_landmarks.MODELS):
        data = name.encode()
        (root / name).write_bytes(data)
        monkeypatch.setitem(variant_landmarks.MODELS, name, sha256(data).hexdigest())
    parser = root / face_parsing.MODEL_NAME
    parser.write_bytes(b"parser")
    monkeypatch.setattr(face_parsing, "MODEL_SHA256", sha256(b"parser").hexdigest())
    return root


def by_name(entries):
    return {e["name"]: e for e in entries}


def test_actual_missing_and_corrupt_required(installed):
    opts = replace(CullingSettings(), workflow_version=3)
    dino = pilot_assets.pilot_path("dino")
    dino.unlink()
    pilot_assets.pilot_path("blink").write_bytes(b"corrupt")
    r = by_name(health.check_model_health(opts, probe=False))
    assert r["dino"]["required"] and r["dino"]["status"] == "MISSING"
    assert r["blink"]["required"] and r["blink"]["status"] == "CORRUPT"
    assert r["blink"]["sha256"] == sha256(b"corrupt").hexdigest()
    assert {e["name"] for e in health.blocking_problems(r.values())} >= {"dino", "blink"}


def test_optional_group_and_parser_not_blocking(installed, monkeypatch):
    monkeypatch.setenv("OTIS_CULLING_GROUP_MODE", "off")
    pilot_assets.pilot_path("dino").unlink()
    (installed / face_parsing.MODEL_NAME).unlink()
    r = by_name(health.check_model_health(replace(CullingSettings(), workflow_version=3), probe=False))
    for name in ("dino", "clip", "pca", "parser"):
        assert not r[name]["required"]
    assert not health.blocking_problems(r.values())


def test_clip_required_when_configured(installed, monkeypatch):
    monkeypatch.setenv("OTIS_CULLING_GROUP_MODE", "dino-clip")
    pilot_assets.pilot_path("clip").unlink()
    r = by_name(health.check_model_health(replace(CullingSettings(), workflow_version=3), probe=False))
    assert r["clip"]["required"] and r["clip"]["status"] == "MISSING"


def test_hash_ok_not_loader_success(installed, monkeypatch):
    def probe(name, path, settings):
        if name == "dino":
            raise RuntimeError("loader rejected model")
        return "FAKE_TEST_PROVIDER"
    monkeypatch.setattr(health, "_probe_model", probe)
    r = by_name(health.check_model_health(replace(CullingSettings(), workflow_version=3)))
    assert r["dino"]["status"] == "LOAD_FAILED"
    assert "loader rejected model" in r["dino"]["reason"]
    assert r["face"]["status"] == "OK"
    assert r["face"]["provider"] == "FAKE_TEST_PROVIDER"


def test_bundled_resolution_and_frozen_missing(installed, tmp_path, monkeypatch):
    original = bundled.bundled_face_model()
    assert original
    root = tmp_path / "frozen"
    monkeypatch.setattr(sys, "_MEIPASS", str(root), raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    r = by_name(health.check_model_health(replace(CullingSettings(), workflow_version=3), probe=False))
    assert r["face"]["status"] == "MISSING"
    assert Path(r["face"]["path"]) == root / "assets" / "models" / "face_landmarker.task"


def test_runtime_failure_does_not_pass_required_provider():
    entries = [{"name":"face", "required":True, "status":"OK"},
               {"name":"pose", "required":True, "status":"OK"}]
    record = type("Record", (), {"status":"OK", "diagnostics":["FACE_MODEL_ERROR:RuntimeError"],
                                "face_evidence": {"eye_status":"UNKNOWN"},
                                "quality_evidence":{"variant_observation":{"status":"MEASURED","people":[]}}})()
    assert health.runtime_problems([record], entries)
    record.diagnostics=[]
    record.face_evidence={"eye_status":"NO_FACE", "face_observations": [], "model_provider":"CPU"}
    assert not health.runtime_problems([record], entries)


def test_worker_blocks_before_scan_on_model_failure(qtbot, tmp_path, monkeypatch):
    from otis_culling.app import AnalysisWorker
    from otis_culling.workflows import stream_analysis
    worker = AnalysisWorker(tmp_path, replace(CullingSettings(), workflow_version=3))
    worker.source_roots = (tmp_path, None)
    worker.model_health_provider = lambda settings, **kw: [
        {"name":"face", "required":True, "status":"LOAD_FAILED", "reason":"test loader failure"}]
    calls=[]
    monkeypatch.setattr(stream_analysis, "analyze_stream", lambda *a, **kw: calls.append(a))
    with qtbot.waitSignal(worker.failed, timeout=10000) as caught:
        worker.start()
    assert "MODEL_HEALTH_BLOCKED" in caught.args[0]
    assert calls == [] and not worker.isRunning()


def test_receipt_rejects_hash_only_and_missing_health(installed):
    opts = replace(CullingSettings(), workflow_version=3)
    entries = health.check_model_health(opts, probe=False)
    manifest = [{"path":e["path"], "sha256":e["sha256"]} for e in entries]
    assert not health.validate_health_receipt(entries, manifest)
    for e in entries:
        if e["required"]:
            e["provider"] = "CPU"
    assert health.validate_health_receipt(entries, manifest)
    assert not health.validate_health_receipt(entries[:-3], manifest)
    entries[0]["sha256"] = "wrong"
    assert not health.validate_health_receipt(entries, manifest)


def test_required_runtime_identity_cannot_change():
    a=[{"name":"face","required":True,"path":"model","sha256":"good","status":"OK"}]
    b=[dict(a[0],sha256="changed")]
    assert health.identity_problems(a,b)
    assert not health.identity_problems(a,a)
