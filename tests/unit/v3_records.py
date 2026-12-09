"""Small builders for workflow-3 records used by the culling-quality tests."""
from pathlib import Path

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.otis_profiles import factory_snapshot, snapshot_settings


def photo(root: Path, name: str = "a.jpg", *, issues=(), t: float = 1_800_000_000.0,
          confidence: str = "EXIF") -> PhotoAnalysis:
    path = Path(root) / name
    if not path.exists():
        path.write_bytes(b"fixture")
    asset = PhotoAsset(name, path, Path(root), name, width=1600, height=1067,
                       captured_at=t, timestamp_confidence=confidence)
    return PhotoAnalysis(asset, PhotoDecision(name, issues=set(issues)), workflow_version=3,
                         eye_status="OPEN", status="OK")


def face(**overrides) -> dict:
    data = dict(face_id="face-0", significance="SUBJECT", face_region=[.40, .20, .10, .14],
                face_width_px=120, validity="VALID", left_ear=.28, right_ear=.27,
                left_blink_score=-2.0, right_blink_score=-2.1, blink_score=-2.05,
                normalized_face_blur=.20, head_direction="FRONT", eye_gaze="CAMERA",
                visibility={"left_eye": "CLEAR", "right_eye": "CLEAR", "nose": "CLEAR", "mouth": "CLEAR"},
                smile=.1, squint=.1, pitch=0.0, yaw=0.0, eye_status="OPEN",
                facial_measurement_version=3, eye_rule=2)
    data.update(overrides)
    return data


def settings(mode: str = "automatic", **params) -> CullingSettings:
    policy = factory_snapshot(mode)
    policy["params"].update(params)
    return snapshot_settings(CullingSettings(workflow_version=3), policy)
