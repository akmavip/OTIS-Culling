import cv2
import numpy as np

from otis_culling.core import disposition
from otis_culling.culling.decision_policy import evaluate
from otis_culling.media.motion_blur import is_motion_blur, measure_motion_blur
from v3_records import face, photo, settings


def _texture():
    rng = np.random.default_rng(1)
    return cv2.resize(rng.integers(0, 255, (120, 180, 3), dtype=np.uint8), (1500, 1000), interpolation=cv2.INTER_LINEAR)


def test_motion_measure_separates_streaks_from_sharp_and_soft():
    sharp = _texture()
    kernel = np.zeros((31, 31), np.float32)
    kernel[15, :] = 1 / 31
    assert not is_motion_blur(measure_motion_blur(sharp))
    assert is_motion_blur(measure_motion_blur(cv2.filter2D(sharp, -1, kernel)))
    assert not is_motion_blur(measure_motion_blur(cv2.GaussianBlur(sharp, (0, 0), 6)))
    flat = measure_motion_blur(np.full((600, 900, 3), 128, np.uint8))
    assert flat["ratio"] == 1.0 and not is_motion_blur(flat)


def test_motion_blur_without_faces(tmp_path):
    record = photo(tmp_path, "a.jpg", issues=["MOTION_BLUR"])
    record.eye_status = "NO_FACE"
    evaluate(record, settings("automatic"))
    assert disposition(record) == "reject"


def test_sharp_main_face_vetoes_motion_and_largest_face_decides_blur(tmp_path):
    record = photo(tmp_path, "a.jpg", issues=["MOTION_BLUR"])
    record.face_evidence["face_observations"] = [face(normalized_face_blur=.30)]
    record.quality_evidence["subject_context"] = {"face_ids": ["face-0"]}
    evaluate(record, settings("automatic"))
    assert disposition(record) == "keep"
    blurry = photo(tmp_path, "b.jpg", issues=["BLUR"])
    blurry.face_evidence["face_observations"] = [
        face(face_id="face-0", face_width_px=200, normalized_face_blur=.01),
        face(face_id="face-1", face_width_px=90, normalized_face_blur=.30)]
    blurry.quality_evidence["subject_context"] = {"face_ids": ["face-0", "face-1"]}
    evaluate(blurry, settings("automatic"))
    assert disposition(blurry) == "reject"
