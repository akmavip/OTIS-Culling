"""CM07: face blur evidence has calibrated domain, no fabricated missing scores."""
import pytest
from otis_culling.media.quality_metrics import (
    FaceBlurObservation, classify_face_blur, calculate_face_blur
)


def test_source_normalization_and_small_face_unknown():
    assert calculate_face_blur(1.0,4.0,54) is None
    assert calculate_face_blur(None,4.0,120) is None
    assert calculate_face_blur(1.0,4.0,100) == pytest.approx(0.0625)
    assert calculate_face_blur(0.32,4.0,200) == pytest.approx(0.05656854)


def test_sensitivity_interpolation_and_disabled():
    from otis_culling.analysis import blur_threshold
    assert blur_threshold(0) is None
    for value,expected in ((33,0.045),(67,0.0516),(100,0.059)):
        assert blur_threshold(value) == pytest.approx(expected)
    assert classify_face_blur([],67).status == "UNKNOWN"
    assert classify_face_blur([FaceBlurObservation("f",0.03)],0).status == "DISABLED"


def test_one_sharp_face_prevents_whole_photo_blur_label():
    labels = [FaceBlurObservation("front",0.07),FaceBlurObservation("side",0.02)]
    result = classify_face_blur(labels,67)
    assert result.status == "OK"
    assert result.issue_code is None


def test_all_valid_faces_must_be_blurred_and_unknown_faces_are_not_scores():
    labels = [FaceBlurObservation("front",0.03),
              FaceBlurObservation("side",0.02), FaceBlurObservation("tiny",None)]
    result = classify_face_blur(labels,67)
    assert result.status == "ISSUE"
    assert result.face_ids == ("front", "side")
    assert result.issue_code == "BLUR"
