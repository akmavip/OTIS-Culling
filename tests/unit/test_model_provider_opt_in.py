"""Optional model loading must be an explicit local opt-in, not implicit vendor reuse."""
from pathlib import Path

from otis_culling.face import default_model_paths


def test_does_not_autoload_original_commercial_app_models(monkeypatch,tmp_path):
    # Neither a private research model nor an open bundle is installed here.
    monkeypatch.setattr("sys._MEIPASS",str(tmp_path/"no-bundle"),raising=False)
    monkeypatch.setenv("LOCALAPPDATA",str(tmp_path))
    monkeypatch.delenv("OTIS_CULLING_FACE_LANDMARKER", raising=False)
    monkeypatch.delenv("OTIS_CULLING_BLINKCNN", raising=False)
    assert default_model_paths() == (None, None)


def test_explicit_model_paths_are_used_only_if_files_exist(monkeypatch, tmp_path):
    face = tmp_path / "licensed_test_only.task"
    blink = tmp_path / "licensed_test_only.onnx"
    face.write_bytes(b"synthetic placeholder, never used for inference")
    blink.write_bytes(b"synthetic placeholder")
    monkeypatch.setenv("OTIS_CULLING_FACE_LANDMARKER", str(face))
    monkeypatch.setenv("OTIS_CULLING_BLINKCNN", str(blink))
    assert default_model_paths() == (face, blink)
    blink.unlink()
    assert default_model_paths() == (face, None)
