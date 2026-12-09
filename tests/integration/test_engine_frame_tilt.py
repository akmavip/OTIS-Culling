"""Real engine links measured upright frame tilt to warning-only decisions."""
from math import radians, tan
from hashlib import sha256
import cv2
import numpy as np
from PIL import Image

from otis_culling.core import CullingSettings
from otis_culling.engine import analyze_folder


def test_real_engine_persists_upright_tilt_and_only_warns_when_enabled(tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    rgb = np.full((280, 360, 3), 24, dtype=np.uint8)
    x0, x1 = 42, 316
    rise = tan(radians(14)) * (x1 - x0) / 2
    for center in np.linspace(48, 230, 5):
        cv2.line(rgb, (x0, round(center-rise)), (x1, round(center+rise)),
                 (230, 230, 230), 3, cv2.LINE_AA)
    upright = Image.fromarray(rgb)
    exif = Image.Exif()
    exif[274] = 6
    photo = source / "tilted.jpg"
    upright.transpose(Image.Transpose.ROTATE_90).save(photo, quality=95, exif=exif)
    before = sha256(photo.read_bytes()).hexdigest()
    default, = analyze_folder(source)
    warned, = analyze_folder(source, CullingSettings(tilt_enabled=True))
    higher, = analyze_folder(source, CullingSettings(tilt_enabled=True, intentional_tilt_deg=20))
    assert "TILT_WARNING" not in default.decision.issues
    assert "TILT_WARNING" in warned.decision.issues
    assert "FRAME_TILT_REVIEW_ONLY" in warned.diagnostics
    assert "TILT_WARNING" not in higher.decision.issues
    raw = warned.quality_evidence["frame_tilt"]
    assert 12 <= raw["measured_degrees"] <= 16
    assert raw["method"] == "frame-lines-v1-unvalidated"
    assert warned.asset.width == 360 and warned.asset.height == 280
    assert all(record.decision.auto_keep for record in (default, warned, higher))
    assert sha256(photo.read_bytes()).hexdigest() == before


def test_face_roll_without_frame_lines_never_creates_tilt_warning(tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    Image.new("RGB", (360, 280), (60, 60, 60)).save(source / "flat.jpg")

    class FaceProvider:
        review_only = True

        def analyze(self, rgb):
            return {"face_count": 1, "eye_status": "OPEN", "roll_deg": 30,
                    "pitch_deg": 40, "issues": []}

    record, = analyze_folder(source, CullingSettings(tilt_enabled=True),
                             face_analyzer=FaceProvider())
    assert record.quality_evidence["frame_tilt"]["measured_degrees"] is None
    assert record.quality_evidence["frame_tilt"]["abstention_reason"]
    assert "TILT_WARNING" not in record.decision.issues
    assert record.decision.auto_keep
