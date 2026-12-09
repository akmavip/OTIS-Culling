"""Synthetic contracts for the Task 1.7 building blocks."""
import cv2
import numpy as np
import pytest

from otis_culling.sources.fingerprints import FingerprintCancelled


@pytest.mark.parametrize(
    "style, upper",
    [
        ("strict", (.26, .34, .25, .30, .075, 10, 13)),
        ("balanced", (.32, .40, .32, .38, .09, 12, 16)),
        ("compact", (.40, .45, .40, .45, .10, 15, 20)),
    ],
)
def test_preset_uses_approved_upper_thresholds_and_legacy_near_ratios(style, upper):
    from otis_culling.culling.variant_policy import variant_near_thresholds, variant_thresholds

    names = ("body", "hand", "smile", "squint", "ear", "pitch", "yaw")
    ratios = (.11/.26, .15/.34, .10/.25, .12/.30, .035/.075, 4/10, 5/13)
    assert variant_thresholds(style) == dict(zip(names, upper))
    assert variant_near_thresholds(style) == pytest.approx(
        {name: value * ratio for name, value, ratio in zip(names, upper, ratios)}
    )
    thresholds = variant_thresholds(style)
    thresholds["body"] = 999
    assert variant_thresholds(style)["body"] == upper[0]


@pytest.mark.parametrize("style, version", [("off", 1), ("balanced", 0)])
def test_legacy_and_off_do_not_enable_unified_thresholds(style, version):
    from otis_culling.culling.variant_policy import variant_near_thresholds, variant_thresholds

    assert variant_thresholds(style, version) == {}
    assert variant_near_thresholds(style, version) == {}


def test_invalid_threshold_preset_raises():
    from otis_culling.culling.variant_policy import variant_thresholds

    with pytest.raises(ValueError):
        variant_thresholds("unknown")
    with pytest.raises(ValueError):
        variant_thresholds("strict", 2)


def textured_rgb():
    rng = np.random.default_rng(7342)
    frame = np.zeros((360, 400, 3), np.uint8)
    for _ in range(600):
        x, y = rng.integers((0, 0), (400, 360))
        color = tuple(int(v) for v in rng.integers(30, 255, size=3))
        cv2.circle(frame, (int(x), int(y)), int(rng.integers(2, 10)), color, -1)
    return frame


def test_orb_geometry_verifies_an_upright_translation():
    from otis_culling.culling.geometric_match import verify_pair_geometry

    left = textured_rgb()
    translated = cv2.warpAffine(left, np.float32([[1, 0, 18], [0, 1, -12]]), (400, 360))
    result = verify_pair_geometry(left, translated, {"allow_sift": False})
    assert result["status"] == "VERIFIED"
    assert result["method"] == "ORB"
    assert result["inliers"] >= 40
    assert result["inlier_ratio"] >= .25
    assert result["reprojection_error"] <= 3
    assert result["overlap_left"] == pytest.approx((382 * 348)/(400 * 360), abs=.02)
    assert result["overlap_right"] == pytest.approx((382 * 348)/(400 * 360), abs=.02)
    assert np.asarray(result["transform"])[:, 2] == pytest.approx([18, -12], abs=1.5)


def test_sift_zoom_checks_both_canvases_and_preserves_wide_close(monkeypatch):
    from otis_culling.culling.geometric_match import verify_pair_geometry

    # Force ORB's normal no-descriptor result; the SIFT match is computed on real pixels.
    class EmptyFeatures:
        def detectAndCompute(self, image, mask):
            return (), None

    monkeypatch.setattr(cv2, "ORB_create", lambda *args, **kwargs: EmptyFeatures())
    left = textured_rgb()
    zoom = 1.24
    close = cv2.warpAffine(left, np.float32([[zoom, 0, -48], [0, zoom, -43]]), (400, 360))
    result = verify_pair_geometry(left, close, {})
    assert result["status"] == "VERIFIED"
    assert result["method"] == "SIFT"
    assert result["overlap_left"] == pytest.approx(zoom ** -2, abs=.025)
    assert result["overlap_right"] == pytest.approx(1, abs=.02)
    assert verify_pair_geometry(left, close, {"keep_wide_and_close": True})["status"] == "UNKNOWN"
    assert verify_pair_geometry(left, close, {"allow_sift": False})["status"] == "UNKNOWN"

    tighter = cv2.warpAffine(left, np.float32([[1.40, 0, -80], [0, 1.40, -72]]), (400, 360))
    insufficient = verify_pair_geometry(left, tighter, {})
    assert insufficient["status"] == "UNKNOWN"
    assert insufficient["reason"] == "insufficient_overlap"
    assert insufficient["overlap_left"] < .60 <= insufficient["overlap_right"]


def test_missing_image_evidence_stays_unknown():
    from otis_culling.culling.geometric_match import verify_pair_geometry

    flat = np.full((200, 200, 3), 80, np.uint8)
    assert verify_pair_geometry(flat, flat, {})["status"] == "UNKNOWN"
    assert verify_pair_geometry(flat[..., 0], flat, {})["status"] == "UNKNOWN"


def test_cancelled_geometry_exits_before_feature_detection(monkeypatch):
    from otis_culling.culling.geometric_match import verify_pair_geometry

    monkeypatch.setattr(cv2, "ORB_create", lambda *args, **kwargs: pytest.fail("ORB called after cancel"))
    image = textured_rgb()
    with pytest.raises(FingerprintCancelled):
        verify_pair_geometry(image, image, {}, should_cancel=lambda: True)
