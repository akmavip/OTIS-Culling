"""YuNet must load when the models folder sits under a non-ASCII path."""
from pathlib import Path
import shutil

import numpy as np
import pytest

from otis_culling.models import face_locator, installed, pilot_assets

REPO_MODELS = Path(installed.__file__).resolve().parents[3] / "models"


def test_yunet_is_loaded_from_memory_not_from_a_path(tmp_path, monkeypatch):
    name, _ = pilot_assets.REFERENCE_FILES["yunet"]
    source = REPO_MODELS / name
    if not source.is_file():
        pytest.skip("models folder not present")
    folder = tmp_path / "Thư mục có dấu" / "models"
    folder.mkdir(parents=True)
    shutil.copy2(source, folder / name)
    monkeypatch.setenv("OTIS_CULLING_MODELS", str(folder))
    import cv2
    real_create = cv2.FaceDetectorYN.create
    calls = []

    def spy(*args):
        calls.append(args)
        return real_create(*args)

    monkeypatch.setattr(cv2.FaceDetectorYN, "create", spy)
    locator = face_locator.FaceLocator()
    assert locator.model is not None
    assert calls and calls[0][0] == "onnx" and isinstance(calls[0][1], np.ndarray)
    assert locator.locate(np.zeros((240, 320, 3), np.uint8)) == []
