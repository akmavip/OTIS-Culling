"""Upright-frame structural tilt and its review-only warning."""
from __future__ import annotations

from dataclasses import dataclass
from math import atan2, degrees, hypot, isfinite, pi, radians, tan
from statistics import median

import cv2
import numpy as np


MAX_FRAME_SIDE = 320
MIN_LINES = 3
MIN_CONSENSUS = 0.72


@dataclass(frozen=True)
class FrameTiltMeasurement:
    measured_degrees: float | None = None
    confidence: float | None = None
    abstention_reason: str | None = None
    method: str = "frame-lines-v1-unvalidated"


@dataclass(frozen=True)
class PoseObservation:
    status: str
    issue_code: str | None = None
    measured_degrees: float | None = None


def measure_frame_tilt(rgb: np.ndarray) -> FrameTiltMeasurement:
    """Estimate clockwise frame slope from independent near-axis structures."""
    if rgb.ndim != 3 or rgb.shape[2] != 3 or rgb.dtype != np.uint8:
        return FrameTiltMeasurement(abstention_reason="INVALID_RGB_FRAME")
    height, width = rgb.shape[:2]
    if min(height, width) < 48:
        return FrameTiltMeasurement(abstention_reason="FRAME_TOO_SMALL")
    scale = min(1.0, MAX_FRAME_SIDE / max(width, height))
    width, height = round(width * scale), round(height * scale)
    short_side = min(width, height)
    if short_side < 32:
        return FrameTiltMeasurement(abstention_reason="FRAME_TOO_SMALL")
    if scale < 1.0:
        rgb = cv2.resize(rgb, (width, height), interpolation=cv2.INTER_LINEAR)

    edges = cv2.Canny(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), 65, 150)
    if np.count_nonzero(edges) > edges.size / 3:
        return FrameTiltMeasurement(abstention_reason="EXCESSIVE_EDGE_DENSITY")
    segments = cv2.HoughLinesP(
        edges, 1, pi / 180, threshold=max(20, short_side // 9),
        minLineLength=max(24, short_side // 5), maxLineGap=max(4, short_side // 24),
    )
    if segments is None:
        return FrameTiltMeasurement(abstention_reason="NO_STRUCTURAL_LINES")

    candidates = []
    for x0, y0, x1, y1 in segments.reshape(-1, 4):
        dx, dy = x1 - x0, y1 - y0
        angle = (degrees(atan2(dy, dx)) + 45) % 90 - 45
        if abs(angle) > 28:
            continue
        horizontal = abs(dx) >= abs(dy)
        slope = tan(radians(angle))
        x_mid, y_mid = (x0 + x1) / 2, (y0 + y1) / 2
        position = (y_mid - slope * (x_mid - width / 2) if horizontal
                    else x_mid + slope * (y_mid - height / 2))
        candidates.append((hypot(dx, dy), horizontal, position, angle))

    # One physical edge often yields several Hough segments or both edges of a
    # thick stroke. Count closely parallel segments on the same line once.
    lines = []
    for weight, horizontal, position, angle in sorted(candidates, reverse=True):
        if any(horizontal == axis and abs(position - offset) < 8 and abs(angle - slope) < 3
               for _, axis, offset, slope in lines):
            continue
        lines.append((weight, horizontal, position, angle))
        if len(lines) == 64:
            break
    if len(lines) < MIN_LINES:
        return FrameTiltMeasurement(abstention_reason="INSUFFICIENT_INDEPENDENT_LINES")

    center = median(angle for _, _, _, angle in lines)
    agreeing = [(weight, angle) for weight, _, _, angle in lines if abs(angle - center) <= 3]
    support = sum(weight for weight, _ in agreeing)
    confidence = support / sum(weight for weight, _, _, _ in lines)
    if len(agreeing) < MIN_LINES or confidence < MIN_CONSENSUS:
        return FrameTiltMeasurement(
            confidence=confidence, abstention_reason="INCONSISTENT_STRUCTURAL_ANGLES"
        )
    angle = sum(weight * angle for weight, angle in agreeing) / support
    return FrameTiltMeasurement(measured_degrees=angle, confidence=confidence)


def classify_tilt(angle_deg: float | None, *, enabled: bool = False,
                  threshold_deg: float = 10.0) -> PoseObservation:
    if not enabled:
        return PoseObservation("DISABLED")
    if type(angle_deg) not in (int, float) or not isfinite(angle_deg):
        return PoseObservation("UNKNOWN")
    if abs(angle_deg) > threshold_deg:
        return PoseObservation("WARNING", "TILT_WARNING", float(angle_deg))
    return PoseObservation("OK", None, float(angle_deg))
