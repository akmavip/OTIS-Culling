from pathlib import Path
import os
import shutil

import numpy as np
from PIL import Image

from otis_culling.core import CullingSettings
from otis_culling.engine import PhotoAnalysis, analyze_folder


def make_photo(path: Path, pattern="solid"):
    image = np.zeros((256, 256, 3), dtype=np.uint8)
    image[:, :] = [160, 90, 40]
    if pattern == "checker":
        image[::8, :] = [255, 255, 255]
        image[:, ::8] = [10, 10, 10]
    Image.fromarray(image, mode="RGB").save(path)


def test_duplicate_group_keeps_one_of_two_and_preserves_source(tmp_path):
    make_photo(tmp_path / "a.jpg")
    shutil.copyfile(tmp_path / "a.jpg", tmp_path / "b.jpg")
    make_photo(tmp_path / "other.jpg", "checker")
    timestamp = (tmp_path / "a.jpg").stat().st_mtime
    for name in ("a.jpg", "b.jpg", "other.jpg"):
        os.utime(tmp_path / name, (timestamp, timestamp))
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.jpg")}
    progress = []
    analyses = analyze_folder(tmp_path, CullingSettings(), on_progress=lambda i, n: progress.append((i, n)))
    assert len(analyses) == 3
    assert progress[-1] == (3, 3)
    duplicates = [x for x in analyses if x.decision.group_id]
    assert len(duplicates) == 2
    assert sum(x.decision.is_kept for x in duplicates) == 1  # PERCENT30, 2 -> 1
    assert all(x.decision.machine_rank in (1, 2) for x in duplicates)
    assert sum(not x.decision.is_kept for x in analyses) == 1
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.jpg")} == before


def test_missing_eye_model_does_not_invent_closed_eye(tmp_path):
    make_photo(tmp_path / "portrait.jpg")
    results = analyze_folder(tmp_path, CullingSettings(), face_analyzer=None)
    assert len(results) == 1
    assert "EYES_CLOSED" not in results[0].decision.issues
    assert results[0].eye_status in ("UNKNOWN", "UNAVAILABLE", "NO_FACE")
    assert isinstance(results[0].thumbnail_png, bytes)
    assert results[0].thumbnail_png.startswith(b"\x89PNG")


def test_invalid_jpeg_reports_error_without_dropping_asset(tmp_path):
    source = tmp_path / "bad.jpg"
    source.write_bytes(b"this-is-not-an-image")
    results = analyze_folder(tmp_path, CullingSettings())
    assert len(results) == 1
    assert results[0].status == "UNREADABLE"
    assert "UNREADABLE" in results[0].decision.issues
    assert source.read_bytes() == b"this-is-not-an-image"


def test_user_override_never_clears_duplicate_labels(tmp_path):
    make_photo(tmp_path / "a.jpg")
    shutil.copyfile(tmp_path / "a.jpg", tmp_path / "b.jpg")
    results = analyze_folder(tmp_path, CullingSettings())
    rejected = next(x for x in results if not x.decision.is_kept)
    assert "DUPLICATE" in rejected.decision.issues
    rejected.decision.set_manual(True)
    assert rejected.decision.is_kept is True
    assert "DUPLICATE" in rejected.decision.issues


def test_confident_face_blur_sets_reject_and_preserves_real_focus_region(tmp_path):
    make_photo(tmp_path / "portrait.jpg")

    class StubFaceAnalyzer:
        def analyze(self, rgb):
            return {
                "eye_status": "OPEN",
                "issues": ["BLUR"],
                "face_count": 1,
                "face_regions": [(0.12, 0.22, 0.35, 0.42)],
                "normalized_face_blur": [0.01],
            }

    result = analyze_folder(tmp_path, CullingSettings(), face_analyzer=StubFaceAnalyzer())[0]
    assert result.decision.is_kept is False
    assert "BLUR" in result.decision.issues
    assert result.face_regions == [(0.12, 0.22, 0.35, 0.42)]
