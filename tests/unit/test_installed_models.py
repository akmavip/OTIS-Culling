"""Frozen builds in a checkout and portable installations both find runtime models.

Nothing depends on an absolute path recorded on another computer, so the whole
folder can be cloned, copied or moved without breaking model loading.
"""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import shutil
import sys
from unittest.mock import MagicMock

import pytest

from otis_culling.core import CullingSettings
from otis_culling.face import LocalFaceAnalyzer, default_model_paths
from otis_culling.models import embeddings, face_parsing, installed as installed_models
from otis_culling.models import pilot_assets, variant_landmarks
from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore, retryable_analysis


def _place_exe(monkeypatch, folder: Path) -> Path:
    monkeypatch.setattr(sys, "executable", str(folder / "OTIS_CULLING.exe"))
    return folder / "models"


@pytest.fixture
def installed(tmp_path, monkeypatch):
    for key in ("OTIS_CULLING_MODELS", "OTIS_CULLING_GROUP_MODE",
                "OTIS_CULLING_BLINKCNN", "OTIS_CULLING_FACE_LANDMARKER"):
        monkeypatch.delenv(key, raising=False)
    root = tmp_path / "Ảnh có dấu" / "OTIS_CULLING"
    root.mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    _place_exe(monkeypatch, root)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "private"))
    monkeypatch.setattr("otis_culling.models.bundled.bundled_face_model", lambda: None)
    return root


def test_exe_resolves_models_next_to_itself_and_keeps_override(installed, monkeypatch):
    models = installed / "models"
    models.mkdir()
    direct = variant_landmarks.model_paths()
    assert direct == [models / name for name in variant_landmarks.MODELS]
    assert face_parsing.model_path() == models / face_parsing.MODEL_NAME
    assert pilot_assets.pilot_path("dino") == models / "dinov2_small_uint8.onnx"
    monkeypatch.setenv("OTIS_CULLING_MODELS", str(installed / "sub" / ".." / "models"))
    assert variant_landmarks.model_paths() == direct
    custom = installed / "custom"
    monkeypatch.setenv("OTIS_CULLING_MODELS", str(custom))
    assert variant_landmarks.model_paths()[0].parent == custom


def test_source_checkout_uses_repository_models_folder(monkeypatch):
    monkeypatch.delenv("OTIS_CULLING_MODELS", raising=False)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    repo = Path(installed_models.__file__).resolve().parents[3]
    assert installed_models.model_directory() == repo / "models"


def test_frozen_build_uses_repository_models_only_for_checkout_dist(installed, tmp_path, monkeypatch):
    checkout = installed
    (checkout / "pyproject.toml").touch()
    marker = checkout / "src/otis_culling/models/installed.py"
    marker.parent.mkdir(parents=True)
    marker.touch()
    shared = checkout / "models"
    shared.mkdir()
    build = checkout / "dist" / "win64" / "candidate-output"
    build.mkdir(parents=True)
    local = _place_exe(monkeypatch, build)
    local.mkdir()
    (local / "runtime-model-manifest.json").write_text("{}", encoding="utf-8")
    assert pilot_assets.pilot_path("dino").parent == shared
    _place_exe(monkeypatch, checkout / "dist")
    assert installed_models.model_directory() == shared

    handoff = checkout / "dist" / "portable-handoff"
    candidate = handoff / "candidate"
    candidate.mkdir(parents=True)
    (handoff / "RUN_CANDIDATE_ISOLATED.cmd").touch()
    sidecars = _place_exe(monkeypatch, candidate)
    sidecars.mkdir()
    (sidecars / "runtime-model-manifest.json").write_text("{}", encoding="utf-8")
    assert installed_models.model_directory() == shared

    external = tmp_path / "portable-handoff" / "candidate"
    external.mkdir(parents=True)
    (external.parent / "RUN_CANDIDATE_ISOLATED.cmd").touch()
    external_models = _place_exe(monkeypatch, external)
    external_models.mkdir()
    (external_models / "runtime-model-manifest.json").write_text("{}", encoding="utf-8")
    assert installed_models.model_directory() == external_models

    relocated_models = _place_exe(monkeypatch, tmp_path / "dist" / "Xem thử")
    assert installed_models.model_directory() == relocated_models

    _place_exe(monkeypatch, build)
    overridden = tmp_path / "explicit-models"
    monkeypatch.setenv("OTIS_CULLING_MODELS", str(overridden))
    assert installed_models.model_directory() == overridden


def test_copying_the_whole_folder_elsewhere_keeps_models_working(installed, tmp_path, monkeypatch):
    models = installed / "models"
    models.mkdir()
    name, _ = pilot_assets.REFERENCE_FILES["blink"]
    (models / name).write_bytes(b"test pinned eye model")
    monkeypatch.setitem(pilot_assets.REFERENCE_FILES, "blink",
                        (name, sha256(b"test pinned eye model").hexdigest()))
    assert default_model_paths()[1] == models / name
    moved = tmp_path / "Ổ khác" / "Một thư mục mới"
    shutil.copytree(installed, moved)
    shutil.rmtree(installed)
    _place_exe(monkeypatch, moved)
    assert default_model_paths()[1] == moved / "models" / name


def test_group_mode_follows_dino_presence_and_explicit_choice(installed, monkeypatch):
    models = installed / "models"
    models.mkdir()
    assert pilot_assets.group_mode() == "off"
    assert embeddings.CandidateVerifier.configured() is None
    (models / pilot_assets.REFERENCE_FILES["dino"][0]).write_bytes(b"fixture")
    assert pilot_assets.group_mode() == "dino"
    assert embeddings.CandidateVerifier.configured() is not None
    monkeypatch.setenv("OTIS_CULLING_GROUP_MODE", "off")
    assert embeddings.CandidateVerifier.configured() is None


def test_only_pinned_blink_bytes_are_used(installed, monkeypatch):
    models = installed / "models"
    models.mkdir()
    name, _ = pilot_assets.REFERENCE_FILES["blink"]
    blink = models / name
    blink.write_bytes(b"test pinned eye model")
    monkeypatch.setitem(pilot_assets.REFERENCE_FILES, "blink", (name, sha256(blink.read_bytes()).hexdigest()))
    assert default_model_paths()[1] == blink
    blink.write_bytes(b"different")
    assert default_model_paths()[1] is None


def test_only_verified_bytes_reach_mock_landmarkers(installed, monkeypatch):
    models = installed / "models"
    models.mkdir()
    weights = {name: name.encode() + b"\x00fixture" for name in variant_landmarks.MODELS}
    for name, value in weights.items():
        (models / name).write_bytes(value)
        monkeypatch.setitem(variant_landmarks.MODELS, name, sha256(value).hexdigest())
    fake = MagicMock()
    monkeypatch.setitem(sys.modules, "mediapipe", fake)
    analyzer = variant_landmarks.VariantAnalyzer()
    assert analyzer.problem is None
    assert [call.kwargs for call in fake.tasks.BaseOptions.call_args_list] == [
        {"model_asset_buffer": value} for value in weights.values()]
    analyzer.close()
    face_path = models / "face.task"
    face_path.write_bytes(b"face")
    LocalFaceAnalyzer(face_path)._ensure()
    assert fake.tasks.BaseOptions.call_args.kwargs == {"model_asset_buffer": b"face"}
    hand = models / "hand_landmarker.task"
    hand.write_bytes(b"bad")
    calls = fake.tasks.BaseOptions.call_count
    assert "hand_landmarker.task" in variant_landmarks.VariantAnalyzer().problem
    hand.unlink()
    assert "hand_landmarker.task" in variant_landmarks.VariantAnalyzer().problem
    assert fake.tasks.BaseOptions.call_count == calls


def test_checkpoint_key_changes_as_models_appear_or_move(installed, tmp_path, monkeypatch):
    models = installed / "models"
    models.mkdir()
    monkeypatch.setenv("OTIS_CULLING_GROUP_MODE", "dino")
    settings = replace(CullingSettings(), workflow_version=3)

    def key():
        with AnalysisCheckpointStore(tmp_path / "check.db", tmp_path / "photos", None,
                                     settings, "same-provider") as store:
            return store.key

    states = [key()]
    for kind in ("blink", "yunet", "dino", "pca"):
        (models / pilot_assets.REFERENCE_FILES[kind][0]).write_bytes(b"fixture")
        states.append(key())
    for name in variant_landmarks.MODELS:
        (models / name).write_bytes(b"fixture")
        states.append(key())
    monkeypatch.setenv("OTIS_CULLING_GROUP_MODE", "dino-clip")
    states.append(key())
    monkeypatch.setenv("OTIS_CULLING_MODELS", str(installed / "other-models"))
    states.append(key())
    (installed / "other-models").mkdir()
    (installed / "other-models" / face_parsing.MODEL_NAME).write_bytes(b"parser")
    states.append(key())
    assert len(set(states)) == len(states)


def test_variant_model_failure_is_retryable():
    from types import SimpleNamespace
    row = SimpleNamespace(status="ANALYZED", eye_status="OPEN",
                          diagnostics=["VARIANT_MODEL_UNAVAILABLE:FileNotFoundError"])
    assert retryable_analysis(row)


def test_repository_models_match_the_pinned_hashes():
    """The models committed to the repository are exactly the pinned bytes."""
    repo = Path(installed_models.__file__).resolve().parents[3] / "models"
    if not repo.is_dir():
        pytest.skip("models folder not present")
    for name, expected in pilot_assets.REFERENCE_FILES.values():
        assert sha256((repo / name).read_bytes()).hexdigest() == expected, name
    for name, expected in variant_landmarks.MODELS.items():
        assert sha256((repo / name).read_bytes()).hexdigest() == expected, name
    assert sha256((repo / face_parsing.MODEL_NAME).read_bytes()).hexdigest() == face_parsing.MODEL_SHA256

def test_dev_packager_rejects_sidecar_and_requires_shared_lookup(installed, monkeypatch):
    import runpy
    package = runpy.run_path(str(Path(installed_models.__file__).resolve().parents[3] / "tools/package_windows.py"))
    verify = package["verify_shared_model_layout"]
    monkeypatch.setitem(verify.__globals__, "ROOT", installed)
    (installed / "pyproject.toml").touch()
    marker = installed / "src/otis_culling/models/installed.py"
    marker.parent.mkdir(parents=True)
    marker.touch()
    (installed / "models").mkdir()
    out = installed / "dist" / "candidate"
    out.mkdir(parents=True)
    exe = out / "OTIS_CULLING.exe"
    assert verify(exe, installed_models.model_directory) == "../../models"
    with pytest.raises(RuntimeError, match="does not resolve"):
        verify(exe, lambda: out / "models")
    (out / "models").mkdir()
    with pytest.raises(RuntimeError, match="must not contain"):
        verify(exe, installed_models.model_directory)
