"""CM07: explicit calibrated face blur metrics; no guessed model precision."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence
import numpy as np

from ..analysis import blur_threshold
from .exposure import ExposureObservation, analyze_exposure
from .global_blur import GlobalBlurObservation, measure_global_blur
from .pose_warning import FrameTiltMeasurement, measure_frame_tilt


@dataclass(frozen=True)
class FaceBlurObservation:
    face_id: str
    metric: float | None


@dataclass(frozen=True)
class QualityEvidence:
    status: str
    issue_code: str | None = None
    face_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class PhotoMetrics:
    face_blur: QualityEvidence
    exposure: ExposureObservation
    global_blur: GlobalBlurObservation | None = None
    algorithm_version: str = "cm07-v4-raw-evidence"
    frame_tilt: FrameTiltMeasurement = FrameTiltMeasurement()


def calculate_face_blur(net_o: float | None, sd16: float | None,
                        face_width: int) -> float | None:
    """LaplacianVar / grayStd^2 times (width/100)^1.5."""
    from ..analysis import normalized_face_blur
    return normalized_face_blur(net_o, sd16, face_width)


def classify_face_blur(faces: Sequence[FaceBlurObservation],
                       sensitivity: int) -> QualityEvidence:
    threshold = blur_threshold(sensitivity)
    if threshold is None:
        return QualityEvidence("DISABLED")
    valid = [(face.face_id, face.metric) for face in faces
             if face.metric is not None and np.isfinite(face.metric)]
    if not valid:
        return QualityEvidence("UNKNOWN")
    flagged = tuple(face_id for face_id, metric in valid if metric < threshold)
    # Source policy is a photo-level ALL-valid-faces rule. A single sharp
    # subject prevents rejecting the photograph for another blurred face.
    if len(flagged) == len(valid):
        return QualityEvidence("ISSUE", "BLUR", flagged)
    return QualityEvidence("OK")


class QualityMetricsService:
    def analyze(self, rgb: np.ndarray, faces: Sequence[FaceBlurObservation],
                blur_sensitivity: int = 67,
                dark_warning_enabled: bool = False, *, capture_histogram: bool = False) -> PhotoMetrics:
        return PhotoMetrics(
            face_blur=classify_face_blur(faces, blur_sensitivity),
            exposure=analyze_exposure(rgb, enabled=dark_warning_enabled, capture_histogram=capture_histogram),
            global_blur=measure_global_blur(rgb, blur_sensitivity),
            frame_tilt=measure_frame_tilt(rgb),
        )
