"""CM07: independent warning channels never turn darkness alone into reject."""
import numpy as np
from otis_culling.media.exposure import analyze_exposure
from otis_culling.media.pose_warning import classify_tilt
from otis_culling.media.quality_metrics import QualityMetricsService


def test_darkness_is_warning_not_hard_rejection():
    dark = np.zeros((64,64,3),dtype=np.uint8)
    exposure = analyze_exposure(dark,enabled=True)
    assert exposure.warning_code == "DARK_IMAGE"
    assert exposure.auto_reject is False
    assert analyze_exposure(dark,enabled=False).warning_code is None


def test_tilt_is_disabled_by_default_and_does_not_equal_head_down():
    assert classify_tilt(25.0,enabled=False).status == "DISABLED"
    tilt = classify_tilt(13.0,enabled=True,threshold_deg=10.0)
    assert tilt.status == "WARNING"
    assert tilt.issue_code == "TILT_WARNING"
    assert classify_tilt(None,enabled=True).status == "UNKNOWN"
    assert classify_tilt(float("nan"),enabled=True).status == "UNKNOWN"


def test_no_face_signal_does_not_fabricate_blur_rejection():
    rgb = np.zeros((64,64,3),dtype=np.uint8)
    metrics = QualityMetricsService().analyze(rgb,faces=[],blur_sensitivity=67)
    assert metrics.face_blur.status == "UNKNOWN"
    assert metrics.face_blur.issue_code is None
    assert metrics.exposure.auto_reject is False


def _structural_lines(angles):
    import cv2
    from math import radians, tan

    rgb = np.full((280, 360, 3), 24, dtype=np.uint8)
    x0, x1 = 42, 316
    for center, angle in zip(np.linspace(48, 230, len(angles)), angles):
        rise = tan(radians(angle)) * (x1 - x0) / 2
        cv2.line(rgb, (x0, round(center - rise)), (x1, round(center + rise)),
                 (230, 230, 230), 3, cv2.LINE_AA)
    return rgb


def test_upright_structural_consensus_measures_signed_angles_and_abstains():
    import pytest

    service = QualityMetricsService()
    for expected in (0, 14, -12):
        raw = service.analyze(_structural_lines([expected] * 5), faces=[]).frame_tilt
        assert raw.measured_degrees == pytest.approx(expected, abs=1.5)
        assert raw.confidence >= 0.72
        assert raw.method.endswith("unvalidated")
        assert raw.abstention_reason is None
    for frame in (np.full((280, 360, 3), 24, np.uint8),
                  _structural_lines([15]), _structural_lines([16, -16] * 3)):
        raw = service.analyze(frame, faces=[]).frame_tilt
        assert raw.measured_degrees is None
        assert raw.abstention_reason


def test_exif_upright_angle_is_cached_as_a_review_only_warning(tmp_path):
    from dataclasses import asdict
    from PIL import Image
    from otis_culling.analysis import load_rgb
    from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.workflows.reclassify import CachedReclassifier, EvidenceContext

    upright = Image.fromarray(_structural_lines([14] * 5))
    rotated = upright.transpose(Image.Transpose.ROTATE_90)
    exif = Image.Exif()
    exif[274] = 6
    path = tmp_path / "rotated.jpg"
    rotated.save(path, quality=95, exif=exif)
    original = path.read_bytes()
    rgb = load_rgb(path)
    assert rgb.shape == (280, 360, 3)
    metrics = QualityMetricsService().analyze(rgb, faces=[])
    assert 12 <= metrics.frame_tilt.measured_degrees <= 16
    record = PhotoAnalysis(
        PhotoAsset("frame", path, tmp_path, path.name), PhotoDecision("frame"),
        quality_evidence=asdict(metrics),
        face_evidence={"pitch_deg": 40, "roll_deg": 35},
    )
    reclassifier = CachedReclassifier()
    keep, = reclassifier.reclassify([record], CullingSettings())
    assert "TILT_WARNING" not in keep.decision.issues
    warn, = reclassifier.reclassify([record], CullingSettings(tilt_enabled=True))
    assert "TILT_WARNING" in warn.decision.issues
    assert warn.decision.auto_keep
    higher, = reclassifier.reclassify([warn], CullingSettings(tilt_enabled=True, intentional_tilt_deg=20))
    assert "TILT_WARNING" not in higher.decision.issues
    assert higher.quality_evidence == asdict(metrics)
    model_changed, = reclassifier.reclassify(
        [warn], CullingSettings(tilt_enabled=True),
        contexts={"frame": EvidenceContext(model_sha256="different-model")},
    )
    assert "TILT_WARNING" in model_changed.decision.issues
    source_changed, = reclassifier.reclassify(
        [warn], CullingSettings(tilt_enabled=True),
        contexts={"frame": EvidenceContext(source_fingerprints={str(path): {"sha256": "changed"}})},
    )
    assert "TILT_WARNING" not in source_changed.decision.issues
    record.quality_evidence.pop("frame_tilt")
    missing, = reclassifier.reclassify([record], CullingSettings(tilt_enabled=True))
    assert "TILT_WARNING" not in missing.decision.issues
    assert path.read_bytes() == original
