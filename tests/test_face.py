import numpy as np
from otis_culling.face import (
    eye_aspect_ratio, blinkcnn_eye_tensor, classify_eye_metrics,
    LocalFaceAnalyzer,
)


def test_ear_geometry_six_source_landmarks():
    pts = [(0, 0), (2, 1), (8, 1), (10, 0), (8, -1), (2, -1)]
    assert abs(eye_aspect_ratio(pts) - 0.2) < 1e-8


def test_blinkcnn_crop_is_rgb_float32_and_correct_shape():
    image = np.zeros((128, 128, 3), dtype=np.uint8)
    image[:, :] = (100, 150, 200)
    corners = [(42, 40), (48, 38), (56, 38), (62, 40), (56, 42), (48, 42)]
    data = blinkcnn_eye_tensor(image, corners)
    assert data is not None and data.shape == (1, 1, 3, 64, 64)
    assert data.dtype == np.float32
    assert np.isclose(data[0, 0, 0].mean(), 100 / 255, atol=0.01)
    assert np.isclose(data[0, 0, 1].mean(), 150 / 255, atol=0.01)


def test_eye_rules_exclude_squint_open_and_extreme_lookdown():
    assert classify_eye_metrics(ear=0.08, squint=0.9, blink_score=0.9, pitch=5) == "OPEN"
    assert classify_eye_metrics(ear=0.09, squint=0.1, blink_score=0.1, pitch=5) == "OPEN"
    assert classify_eye_metrics(ear=0.08, squint=0.1, blink_score=0.9, pitch=22) == "OPEN"
    assert classify_eye_metrics(ear=0.08, squint=0.1, blink_score=0.9, pitch=13) == "HEAD_DOWN"
    assert classify_eye_metrics(ear=0.08, squint=0.1, blink_score=0.9, pitch=5) == "CLOSED"


def test_absent_blinkcnn_is_not_fabricated_confidence():
    assert classify_eye_metrics(ear=0.12, squint=0, blink_score=None, pitch=None) == "UNKNOWN"
    assert classify_eye_metrics(ear=0.05, squint=0, blink_score=None, pitch=0) == "CLOSED"


def test_unavailable_model_reports_status_without_crashing(tmp_path):
    face = LocalFaceAnalyzer(
        landmarker_path=tmp_path / "not-a-model.task",
        blinkcnn_path=None,
    )
    assert face.available is False
    details = face.analyze(np.zeros((128, 128, 3), dtype=np.uint8))
    assert details["eye_status"] == "UNAVAILABLE"
    assert details["issues"] == []
