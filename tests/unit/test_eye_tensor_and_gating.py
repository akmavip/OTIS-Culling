"""CM08: no fake blink confidence; exact source tensor geometry."""
import numpy as np
from otis_culling.models.eye_inference import EyeClassifier,EyeClassificationInput
from otis_culling.face import blinkcnn_eye_tensor


def test_blink_tensor_and_unvalidated_status():
    rgb=np.full((120,120,3),[120,80,70],dtype=np.uint8)
    eye=[(40,30),(45,27),(55,27),(60,30),(55,33),(45,33)]
    tensor=blinkcnn_eye_tensor(rgb,eye)
    assert tensor is not None and tensor.shape==(1,1,3,64,64)
    assert tensor.dtype==np.float32
    output=EyeClassifier().classify(EyeClassificationInput(
        ear=None,squint=None,blink_score=None,pitch=None,
    ))
    assert output.status=="UNKNOWN"
    assert not output.auto_reject_allowed


def test_eye_thresholds_do_not_force_decision_without_legal_model():
    input=EyeClassificationInput(ear=0.08,squint=0.1,blink_score=0.9,pitch=5)
    result=EyeClassifier().classify(input)
    assert result.status=="CLOSED"
    assert result.auto_reject_allowed is False


def test_face_analysis_retains_measured_eye_rectangles_and_omits_invalid_eyes(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace
    import pytest

    from otis_culling.face import LEFT_EYE, RIGHT_EYE, LocalFaceAnalyzer

    width, height = 200, 100
    landmarks = [SimpleNamespace(x=0.5, y=0.5) for _ in range(478)]
    for indices, points in (
        (LEFT_EYE, ((40, 42), (46, 40), (63, 40), (70, 42), (63, 44), (46, 44))),
        (RIGHT_EYE, ((100, 41), (106, 39), (123, 39), (130, 41), (123, 43), (106, 43))),
    ):
        for index, (x, y) in zip(indices, points):
            landmarks[index] = SimpleNamespace(x=x / width, y=y / height)
    observations = SimpleNamespace(
        face_landmarks=[landmarks], face_blendshapes=[], facial_transformation_matrixes=[],
    )
    monkeypatch.setitem(sys.modules, "mediapipe", SimpleNamespace(
        Image=lambda **kwargs: kwargs["data"], ImageFormat=SimpleNamespace(SRGB=0),
    ))
    model = tmp_path / "landmarks.task"
    model.write_bytes(b"fixture provider")
    analyzer = LocalFaceAnalyzer(model)
    analyzer._detector = SimpleNamespace(detect=lambda image: observations)

    rgb = np.zeros((height, width, 3), dtype=np.uint8)
    result = analyzer.analyze(rgb)
    regions = result["face_observations"][0]["eye_regions"]
    assert regions["left"] == pytest.approx((0.2, 0.4, 0.15, 0.04))
    assert regions["right"] == pytest.approx((0.5, 0.39, 0.15, 0.04))

    landmarks[RIGHT_EYE[0]].x = -0.05
    result = analyzer.analyze(rgb)
    regions = result["face_observations"][0]["eye_regions"]
    assert set(regions) == {"left"}


def test_reference_raw_score_and_pose_boundaries():
    from otis_culling.face import classify_eye_metrics
    def state(ear, score, pitch):
        return classify_eye_metrics(ear=ear, squint=None, blink_score=score, pitch=pitch)
    assert state(0.13, 0.29, 0) == "OPEN"
    assert state(0.13, 0.30, 0) == "CLOSED"
    assert state(0.09, None, 12) == "HEAD_DOWN"
    assert state(0.091, None, 12) == "UNKNOWN"
    assert state(0.09, None, 20) == "OPEN"


def test_background_face_keeps_observation_without_subject_warning():
    from otis_culling.core import CullingSettings
    from otis_culling.models.face_observations import classify_face_observations
    observations = [
        {"ear": .22, "validity": "VALID", "significance": "SUBJECT"},
        {"ear": .08, "validity": "VALID", "significance": "BACKGROUND"},
    ]
    result = classify_face_observations(observations, CullingSettings())
    assert [item["eye_status"] for item in observations] == ["OPEN", "CLOSED"]
    assert result["eye_status"] == "OPEN"
    assert "EYES_CLOSED" not in result["issues"]


def test_small_single_face_retains_unknown_eye_state():
    from otis_culling.core import CullingSettings
    from otis_culling.models.face_observations import classify_face_observations
    result = classify_face_observations(
        [{"ear": .07, "blink_score": .9, "validity": "VALID", "face_width_px": 25}],
        CullingSettings())
    assert result["eye_status"] == "UNKNOWN" and "EYES_CLOSED" not in result["issues"]


def test_contradictory_measurements_go_to_review_and_squint_requires_smile():
    from otis_culling.core import CullingSettings
    from otis_culling.models.face_observations import classify_face_observations
    face = {"validity": "VALID", "eye_rule": 2, "ear": .085, "blink_score": .15,
            "face_width_px": 100, "left_ear": .09, "right_ear": .08}
    result = classify_face_observations([face], CullingSettings())
    assert result["eye_status"] == "UNKNOWN" and "EYE_UNCERTAIN" in result["issues"]
    face.update(ear=.105, squint=.90, smile=.10, blink_score=1.)
    assert classify_face_observations([face], CullingSettings())["eye_status"] == "CLOSED"
    face.update(smile=.9)
    assert classify_face_observations([face], CullingSettings())["eye_status"] == "UNKNOWN"
