"""A clean installation must find only hash/licence verified open face assets."""
from hashlib import sha256
from pathlib import Path
import json
import sys
import shutil

MODEL_SHA="64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"

def test_open_face_asset_is_redistributable_and_selected_without_private_install(monkeypatch,tmp_path):
    from otis_culling.models.bundled import bundled_face_model
    from otis_culling.face import default_model_paths
    from otis_culling.models.manifest import verify_model_manifest
    monkeypatch.setenv("LOCALAPPDATA",str(tmp_path/"clean-profile"))
    monkeypatch.delenv("OTIS_CULLING_FACE_LANDMARKER",raising=False)
    monkeypatch.delenv("OTIS_CULLING_BLINKCNN",raising=False)
    monkeypatch.delenv("OTIS_CULLING_ENABLE_FACE_RESEARCH",raising=False)
    model=bundled_face_model()
    assert model and model.is_file()
    assert sha256(model.read_bytes()).hexdigest()==MODEL_SHA
    assert verify_model_manifest(model).approved
    assert verify_model_manifest(model).manifest.license=="Apache-2.0"
    assert (model.parent/"LICENSE-Apache-2.0.txt").is_file()
    provenance=json.loads((model.parent/"PROVENANCE.json").read_text(encoding="utf-8"))
    assert provenance["sha256"]==MODEL_SHA
    assert len(provenance["model_cards"])==3
    assert default_model_paths()==(model,None)

def test_explicit_missing_model_does_not_silently_replace_user_choice(monkeypatch,tmp_path):
    from otis_culling.face import default_model_paths
    monkeypatch.setenv("OTIS_CULLING_FACE_LANDMARKER",str(tmp_path/"missing.task"))
    monkeypatch.delenv("OTIS_CULLING_BLINKCNN",raising=False)
    assert default_model_paths()==(None,None)

def test_frozen_resource_path_never_depends_on_working_directory(monkeypatch,tmp_path):
    from otis_culling.models.bundled import bundled_face_model
    source=bundled_face_model()
    assert source
    target=tmp_path/"frozen"/"assets"/"models"
    shutil.copytree(source.parent,target)
    monkeypatch.setattr(sys,"_MEIPASS",str(tmp_path/"frozen"),raising=False)
    monkeypatch.chdir(tmp_path)
    assert bundled_face_model()==target/"face_landmarker.task"
    (target/"face_landmarker.task").write_bytes(b"tampered")
    assert bundled_face_model() is None
