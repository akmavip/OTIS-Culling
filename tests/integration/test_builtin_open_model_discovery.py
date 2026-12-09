"""CM08: opt-in open model discovery is provenance-checked and offline."""
from hashlib import sha256
import json
from pathlib import Path

from otis_culling.face import default_model_paths
import pytest

@pytest.fixture(autouse=True)
def no_bundled_provider_in_local_discovery_tests(monkeypatch):
    monkeypatch.setattr("otis_culling.models.bundled.bundled_face_model",lambda:None)



def test_valid_local_appdata_model_is_discovered_after_manifest_check(tmp_path,monkeypatch):
    monkeypatch.delenv("OTIS_CULLING_FACE_LANDMARKER",raising=False)
    monkeypatch.delenv("OTIS_CULLING_BLINKCNN",raising=False)
    monkeypatch.setenv("LOCALAPPDATA",str(tmp_path))
    folder=tmp_path/"OTIS_CULLING"/"models"
    folder.mkdir(parents=True)
    model=folder/"face_landmarker.task"
    model.write_bytes(b"synthetic licensed model fixture")
    metadata={
        "model_id":"open-face-model-v1",
        "sha256":sha256(model.read_bytes()).hexdigest(),
        "license":"Apache-2.0",
        "preprocess_version":"mediapipe-tasks-v1",
    }
    (folder/"face_landmarker.task.manifest.json").write_text(
        json.dumps(metadata),encoding="utf8"
    )
    assert default_model_paths()==(model,None)
    model.write_bytes(b"tampered")
    assert default_model_paths()==(None,None)


def test_absent_model_does_not_search_proprietary_installation(tmp_path,monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA",str(tmp_path))
    monkeypatch.delenv("OTIS_CULLING_FACE_LANDMARKER",raising=False)
    monkeypatch.delenv("OTIS_CULLING_BLINKCNN",raising=False)
    assert default_model_paths()==(None,None)
