"""Exposure warnings are non-destructive; no automatic rejecting for dark photos."""
from __future__ import annotations

from dataclasses import dataclass
import numpy as np


@dataclass(frozen=True)
class ExposureObservation:
    warning_code: str | None
    low_luma_fraction: float
    auto_reject: bool = False
    luma_histogram: tuple[int, ...] | None = None


def analyze_exposure(rgb: np.ndarray, *, enabled: bool = False, capture_histogram: bool = False) -> ExposureObservation:
    image = np.asarray(rgb)
    if image.ndim != 3 or image.shape[2] != 3 or image.size == 0:
        raise ValueError("INVALID_RGB_FRAME")
    # linear luma estimate on upright RGB; diagnostic, never a face-blur substitute.
    pixel = image.astype(np.float32)
    gray = 0.2126 * pixel[:, :, 0] + 0.7152 * pixel[:, :, 1] + 0.0722 * pixel[:, :, 2]
    fraction = float(np.mean(gray < 30.0))
    return ExposureObservation(
        warning_code="DARK_IMAGE" if enabled and fraction >= 0.85 else None,
        low_luma_fraction=fraction,
        luma_histogram=(tuple(np.bincount(gray.clip(0, 255).astype(np.uint8).ravel(),
                                          minlength=256).tolist()) if capture_histogram else None),
    )
