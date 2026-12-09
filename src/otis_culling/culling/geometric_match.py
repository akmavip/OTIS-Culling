"""Bounded affine evidence in upright preview coordinates."""
from __future__ import annotations

from math import atan2, degrees, hypot
from typing import Mapping

import cv2
import numpy as np

from ..sources.fingerprints import FingerprintCancelled


_MAX_SIDE = 450
_MAX_FEATURES = 1500
_MIN_MATCHES = 40
_MIN_INLIER_RATIO = .25
_MAX_REPROJECTION = 3.0
_MIN_OVERLAP = .60


def _result(reason, *, method=None, **measurements):
    result = dict(status="UNKNOWN", reason=reason, method=method, inliers=0,
                  inlier_ratio=0.0, overlap_left=None, overlap_right=None,
                  reprojection_error=None, transform=None)
    result.update(measurements)
    return result


def _check_cancel(should_cancel):
    if should_cancel and should_cancel():
        raise FingerprintCancelled()


def _gray_preview(rgb):
    if (not isinstance(rgb, np.ndarray) or rgb.ndim != 3 or rgb.shape[2] != 3
            or rgb.dtype != np.uint8 or min(rgb.shape[:2]) < 2):
        return None
    height, width = rgb.shape[:2]
    factor = min(1.0, _MAX_SIDE / max(height, width))
    if factor < 1:
        rgb = cv2.resize(rgb, (max(1, round(width * factor)), max(1, round(height * factor))),
                         interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)


def _overlap(from_shape, to_shape, transform):
    height, width = to_shape
    mask = np.ones(from_shape, dtype=np.uint8)
    warped = cv2.warpAffine(mask, transform, (width, height), flags=cv2.INTER_NEAREST)
    return float(np.count_nonzero(warped) / warped.size)


def _feature_pairs(left, right, detector, norm, should_cancel):
    left_keys, left_desc = detector.detectAndCompute(left, None)
    _check_cancel(should_cancel)
    right_keys, right_desc = detector.detectAndCompute(right, None)
    _check_cancel(should_cancel)
    if left_desc is None or right_desc is None or len(right_desc) < 2:
        return []
    matcher = cv2.BFMatcher(norm)
    neighbors = matcher.knnMatch(left_desc[:_MAX_FEATURES], right_desc[:_MAX_FEATURES], k=2)
    best_by_target = {}
    for pair in neighbors:
        if len(pair) != 2 or pair[0].distance >= .75 * pair[1].distance:
            continue
        best = pair[0]
        prior = best_by_target.get(best.trainIdx)
        if prior is None or best.distance < prior.distance:
            best_by_target[best.trainIdx] = best
    return [(left_keys[m.queryIdx].pt, right_keys[m.trainIdx].pt) for m in best_by_target.values()]


def _measure(left, right, detector, norm, method, keep_wide_and_close, should_cancel):
    pairs = _feature_pairs(left, right, detector, norm, should_cancel)
    if len(pairs) < _MIN_MATCHES:
        return _result("insufficient_matches", method=method)
    points_left, points_right = (np.ascontiguousarray(points) for points in
                                 np.asarray(pairs, dtype=np.float32).transpose(1, 0, 2))
    transform, inliers = cv2.estimateAffinePartial2D(
        points_left, points_right, method=cv2.RANSAC, ransacReprojThreshold=_MAX_REPROJECTION,
    )
    _check_cancel(should_cancel)
    if transform is None or not np.isfinite(transform).all() or inliers is None:
        return _result("no_finite_transform", method=method)
    selected = inliers.ravel().astype(bool)
    count = int(selected.sum())
    ratio = count / len(pairs)
    result = _result("insufficient_inliers", method=method, inliers=count, inlier_ratio=ratio)
    if count < _MIN_MATCHES or ratio < _MIN_INLIER_RATIO:
        return result
    scale = hypot(transform[0, 0], transform[1, 0])
    angle = degrees(atan2(transform[1, 0], transform[0, 0]))
    low, high = (.83, 1.2) if keep_wide_and_close else (.5, 2.)
    if not low <= scale <= high or abs(angle) > 5:
        return dict(result, reason="framing_changed")
    projected = points_left[selected] @ transform[:, :2].T + transform[:, 2]
    distance = projected - points_right[selected]
    error = float(np.sqrt(np.mean(np.sum(distance ** 2, axis=1))))
    if not np.isfinite(error):
        return dict(result, reason="reprojection_error")
    result["reprojection_error"] = error
    if error > _MAX_REPROJECTION:
        return dict(result, reason="reprojection_error")
    if abs(np.linalg.det(transform[:, :2])) < 1e-10:
        return dict(result, reason="no_invertible_transform")
    inverse = cv2.invertAffineTransform(transform)
    if not np.isfinite(inverse).all():
        return dict(result, reason="no_finite_transform")
    result.update(overlap_left=_overlap(right.shape, left.shape, inverse),
                  overlap_right=_overlap(left.shape, right.shape, transform))
    if min(result["overlap_left"], result["overlap_right"]) < _MIN_OVERLAP:
        return dict(result, reason="insufficient_overlap")
    return dict(result, status="VERIFIED", reason="matched", transform=transform.tolist())


def verify_pair_geometry(left_rgb, right_rgb, config: Mapping | None = None, should_cancel=None):
    """Verify a partial affine transform with ORB and at most one SIFT fallback.

    The transform maps left to right in the returned bounded preview sizes.
    Geometry alone establishes framing, so callers must verify subject ROIs
    independently before using this evidence for a replacement decision.
    """
    _check_cancel(should_cancel)
    left, right = _gray_preview(left_rgb), _gray_preview(right_rgb)
    if left is None or right is None:
        return _result("invalid_rgb")
    config = config or {}
    keep_wide_and_close = config.get("keep_wide_and_close", False)
    result = _measure(left, right, cv2.ORB_create(nfeatures=_MAX_FEATURES), cv2.NORM_HAMMING,
                      "ORB", keep_wide_and_close, should_cancel)
    if result["status"] != "VERIFIED" and config.get("allow_sift", True):
        _check_cancel(should_cancel)
        result = _measure(left, right, cv2.SIFT_create(nfeatures=_MAX_FEATURES), cv2.NORM_L2,
                          "SIFT", keep_wide_and_close, should_cancel)
    _check_cancel(should_cancel)
    return dict(result, preview_left_shape=left.shape, preview_right_shape=right.shape)
