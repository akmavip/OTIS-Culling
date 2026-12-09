"""An app-private open model must be correctly licensed and hash checked."""
from hashlib import sha256
import json

from otis_culling.face import default_model_paths


def test_appdata_face_model_only_when_manifest_sha_matches(tmp_path,monkeypatch):
    # Exercise custom-model discovery in an installation without bundled assets.
    monkeypatch.setattr("sys._MEIPASS",str(tmp_path/"no-bundle"),raising=False)
    monkeypatch.setenv("LOCALAPPDATA",str(tmp_path))
    monkeypatch.delenv("OTIS_CULLING_FACE_LANDMARKER",raising=False)
    monkeypatch.delenv("OTIS_CULLING_BLINKCNN",raising=False)
    model=tmp_path/"OTIS_CULLING"/"models"/"face_landmarker.task"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"independent licensed fixture")
    assert default_model_paths()==(None,None)
    manifest={
        "model_id":"fixture",
        "sha256":sha256(model.read_bytes()).hexdigest(),
        "license":"Apache-2.0",
        "preprocess_version":"v1",
    }
    (model.parent/(model.name+".manifest.json")).write_text(
        json.dumps(manifest),encoding="utf8"
    )
    assert default_model_paths()==(model,None)
    model.write_bytes(b"model tampered")
    assert default_model_paths()==(None,None)
