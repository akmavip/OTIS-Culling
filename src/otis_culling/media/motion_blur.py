"""Directional streak detector for camera shake and subject motion."""
from __future__ import annotations

from io import BytesIO
from math import atan2, degrees, hypot, isfinite

from PIL import Image
import cv2
import numpy as np

MOTION_RATIO = 1.18
MOTION_MAX_LAPLACIAN = 100.0


def measure_motion_blur(rgb):
    gray = cv2.cvtColor(np.ascontiguousarray(rgb, dtype=np.uint8), cv2.COLOR_RGB2GRAY)
    h, w = gray.shape
    scale = 1024 / max(h, w)
    if scale < 1:
        gray = cv2.resize(gray, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
    laplacian = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    g = gray.astype(np.float32) - float(gray.mean())
    h, w = g.shape
    n = min(h, w)
    y0, x0 = (h - n) // 2, (w - n) // 2
    g = g[y0:y0 + n, x0:x0 + n]
    window = np.outer(np.hanning(n), np.hanning(n))
    power = np.log1p(np.fft.fftshift(np.abs(np.fft.fft2(g * window))))
    yy, xx = np.mgrid[0:n, 0:n] - n // 2
    radius = np.hypot(xx, yy) / n
    angle = np.degrees(np.arctan2(yy, xx)) % 180
    ring = (radius >= .05) & (radius <= .35)
    bins = np.nan_to_num(np.array([power[ring & (angle >= a) & (angle < a + 10)].mean()
                                   if (ring & (angle >= a) & (angle < a + 10)).any() else 0.0
                                   for a in range(0, 180, 10)]))
    top = int(bins.argmax())
    opposite = bins[(top + 9) % 18]
    ratio = float(bins[top] / opposite) if opposite > 0 else 1.0  # flat frames have no direction
    return {"laplacian": round(laplacian, 3), "ratio": round(ratio, 4), "angle": top * 10}


def is_motion_blur(measure):
    return bool(measure) and measure.get("ratio", 0) >= MOTION_RATIO and measure.get("laplacian", 1e9) < MOTION_MAX_LAPLACIAN



def severe_raw_motion_scope(record, settings):
    """Only the versioned RAW path and a measured scene without people."""
    from ..otis_profiles import raw_quality_revision_enabled

    pose = record.quality_evidence.get("variant_observation", {})
    # v11.19 T4: revision 3 also measures the JPG that is primary in JPG + RAW / two folders.
    media = ("RAW", "JPG") if (settings.decision_policy or {}).get("raw_quality_version") == 3 else ("RAW",)
    return (settings.blur_sensitivity > 0 and raw_quality_revision_enabled(settings)
            and record.status == "OK" and record.asset.media_type in media
            and not record.asset.pair_conflict and record.eye_status == "NO_FACE"
            and record.face_count == 0 and not record.face_regions
            and not record.face_evidence.get("face_observations")
            and isinstance(pose, dict) and pose.get("status") == "MEASURED"
            and pose.get("people") == [])


def _supports_motion_axis(tile, angle):
    if tile.std() < 10 or cv2.Laplacian(tile, cv2.CV_32F).var() < 20:
        return False
    x = cv2.Sobel(tile, cv2.CV_32F, 1, 0, scale=.125)
    y = cv2.Sobel(tile, cv2.CV_32F, 0, 1, scale=.125)
    xx, yy, xy = (float(np.mean(v)) for v in (x * x, y * y, x * y))
    power = xx + yy
    if power < 4 or hypot(xx - yy, 2 * xy) < .50 * power:
        return False
    tile_angle = degrees(atan2(2 * xy, xx - yy)) / 2
    return abs((tile_angle - angle + 90) % 180 - 90) <= 15


def _motion_regions(gray, angle):
    return {(y, x) for y, band in enumerate(np.array_split(gray, 3))
            for x, tile in enumerate(np.array_split(band, 3, axis=1))
            if _supports_motion_axis(tile, angle)}


def _distributed(regions):
    return len(regions) >= 4 and len({y for y, _ in regions}) >= 2 and len({x for _, x in regions}) >= 2


def measure_severe_raw_motion(png, global_focus, motion):
    """Corroborate borderline directional blur using the canonical analysis PNG."""
    if not isinstance(global_focus, dict) or not isinstance(motion, dict) or not isinstance(png, bytes):
        return None
    lap, contrast, texture = (global_focus.get(k) for k in (
        "laplacian_variance", "gray_std", "local_structure_std",
    ))
    ratio, angle, motion_lap = (motion.get(k) for k in ("ratio", "angle", "laplacian"))
    if not all(type(v) in (int, float) and isfinite(v)
               for v in (lap, contrast, texture, ratio, angle, motion_lap)):
        return None
    # The global helper already measures local structure only below 20.
    # Reuse that band and require additional spatial corroboration.
    if not (0 <= lap < 20 and contrast >= 20 and texture >= 4
            and 1.10 <= ratio < MOTION_RATIO and 0 <= motion_lap < MOTION_MAX_LAPLACIAN
            and 0 <= angle < 180):
        return None
    try:
        with Image.open(BytesIO(png)) as preview:
            if preview.format != "PNG" or min(preview.size) < 128 or max(preview.size) > 450:
                return None
            rgb = np.asarray(preview.convert("RGB"))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    regions = _motion_regions(gray, angle)
    if not _distributed(regions):
        return None
    return {"version": 1, "supporting_regions": len(regions), "angle": angle}


def confirm_severe_raw_motion(rgb, angle):
    """Require the same direction in multiple regions at two source scales."""
    h, w = rgb.shape[:2]
    if max(h, w) < 600:
        return None
    supports = []
    for side in (450, 600):
        frame = cv2.resize(rgb, (round(side * w / max(h, w)), round(side * h / max(h, w))),
                           interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY).astype(np.float32)
        supports.append(_motion_regions(gray, angle))
    shared = supports[0] & supports[1]
    if not _distributed(shared):
        return None
    return {"version": 2, "supporting_regions": len(shared), "angle": angle}


def has_severe_raw_motion(record, settings):
    evidence = record.quality_evidence.get("severe_raw_motion")
    return (isinstance(evidence, dict) and type(evidence.get("version")) is int
            and evidence["version"] == {1: 1, 2: 2, 3: 2}.get((settings.decision_policy or {}).get("raw_quality_version"))
            and type(evidence.get("supporting_regions")) is int
            and 4 <= evidence["supporting_regions"] <= 9 and severe_raw_motion_scope(record, settings))
