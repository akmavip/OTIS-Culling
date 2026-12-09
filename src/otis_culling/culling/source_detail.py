"""Verify localized differences before collapsing non-portrait frames."""
from collections.abc import Mapping
from contextlib import ExitStack
from functools import lru_cache
from hashlib import file_digest
from math import isfinite
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from .geometric_match import _MAX_SIDE, _gray_preview
from .moment_cache import compare_sources
from .moments import _box, _read_preview


def _detail_result(reason, **measurements):
    result = dict(status="UNKNOWN", reason=reason, corr=None, tail=None, exposure_delta=None,
                  pixels_left=None, pixels_right=None, overlap_left=None, overlap_right=None)
    result.update(measurements)
    return result


def _roi_mask(box, shape):
    height, width = shape
    x, y, box_width, box_height = box
    x0, x1 = round(x * width), round((x + box_width) * width)
    y0, y1 = round(y * height), round((y + box_height) * height)
    mask = np.zeros(shape, dtype=bool)
    mask[max(0, y0):max(0, min(height, y1)), max(0, x0):max(0, min(width, x1))] = True
    return mask, (x1 - x0) * (y1 - y0)


def _support(source, target, transform):
    # The image is bilinearly sampled below. Exclude every sample with an
    # interpolation footprint that touches pixels outside its own ROI.
    weights = cv2.warpAffine(source.astype(np.float32), transform, target.shape[::-1])
    return target & (weights >= 1.0 - 1e-6)


def _aligned_roi_metrics(left, right, transform, shapes, boxes):
    left, right = _gray_preview(left), _gray_preview(right)
    if left is None or right is None or (left.shape, right.shape) != shapes:
        return _detail_result("preview_shape_mismatch")
    left_mask, left_area = _roi_mask(boxes[0], left.shape)
    right_mask, right_area = _roi_mask(boxes[1], right.shape)
    matrix = np.asarray(transform)
    inverse = cv2.invertAffineTransform(matrix)
    if not np.isfinite(inverse).all():
        return _detail_result("invalid_transform")
    supported_left = _support(right_mask, left_mask, inverse)
    supported_right = _support(left_mask, right_mask, matrix)
    count_left, count_right = int(supported_left.sum()), int(supported_right.sum())
    coverage = dict(pixels_left=count_left, pixels_right=count_right,
                    overlap_left=count_left / left_area if left_area else 0.0,
                    overlap_right=count_right / right_area if right_area else 0.0)
    for support in (supported_left, supported_right):
        y, x = np.nonzero(support)
        # The existing unaligned region comparison also needs a 6 px patch.
        if len(x) < 36 or min(np.ptp(x), np.ptp(y)) < 5:
            return _detail_result("insufficient_roi_support", **coverage)

    # Prefer the coarser sampling grid when zoom differs, so agreement cannot
    # be based on duplicate upsampled pixels from the smaller subject view.
    if np.linalg.det(matrix[:, :2]) > 1.0:
        warped = cv2.warpAffine(right.astype(np.float32), inverse, left.shape[::-1])
        a, b = left[supported_left], warped[supported_left]
    else:
        warped = cv2.warpAffine(left.astype(np.float32), matrix, right.shape[::-1])
        a, b = warped[supported_right], right[supported_right]
    if min(a.std(), b.std()) < 7:  # Same texture floor as the existing region check.
        return _detail_result("insufficient_texture", **coverage)
    correlation = float(np.clip(np.corrcoef(a, b)[0, 1], -1., 1.))
    residual = a - b
    exposure = float(np.median(residual))
    tail = float(np.quantile(np.abs(residual - exposure), .90))
    return _detail_result("matched_roi_pixels", status="MEASURED", corr=correlation, tail=tail,
                          exposure_delta=abs(exposure), **coverage)


def compare_region_detail(a, b, geometry):
    """Measure aligned grayscale detail on caller-matched upright subject ROIs.

    ``geometry`` is the left-to-right verified preview transform with the
    pair's normalized (x, y, width, height) ``roi_left`` and ``roi_right``.
    Overlaps measure common support separately against each full input ROI.
    Correlation, exposure offset and median-adjusted tail are measurements,
    with no decision implied for partially covered or changed subjects.
    """
    if not isinstance(geometry, Mapping) or geometry.get("status") != "VERIFIED":
        return _detail_result("geometry_unverified")
    shapes = tuple(geometry.get(key) for key in ("preview_left_shape", "preview_right_shape"))
    if any(not isinstance(shape, (tuple, list)) or len(shape) != 2 or
           not all(type(side) is int and 2 <= side <= _MAX_SIDE for side in shape) for shape in shapes):
        return _detail_result("invalid_preview_shape")
    boxes = tuple(_box(geometry.get(key)) for key in ("roi_left", "roi_right"))
    if any(box is None or not all(-1.0 < value < 1.0 for value in box[:2]) or max(box[2:]) > 1.0
           for box in boxes):
        return _detail_result("invalid_roi")
    try:
        matrix = np.asarray(geometry.get("transform"), dtype=np.float64)
    except (TypeError, ValueError, OverflowError):
        return _detail_result("invalid_transform")
    if matrix.shape != (2, 3) or not np.isfinite(matrix).all():
        return _detail_result("invalid_transform")
    with np.errstate(over="ignore", invalid="ignore"):
        determinant = np.linalg.det(matrix[:, :2])
    if not isfinite(determinant) or determinant <= 0:
        return _detail_result("invalid_transform")

    try:
        result = compare_sources(a, b, _read_preview, _aligned_roi_metrics,
                                 tuple(map(tuple, matrix)), tuple(map(tuple, shapes)), tuple(map(tuple, boxes)))
    except cv2.error:
        return _detail_result("invalid_transform")
    # The wrapper caches measurements by verified content and parameters. A
    # mutable dictionary returned to the caller must not change that cache.
    return dict(result) if result is not None else _detail_result("source_unavailable")


def check_source_detail(first, second):
    keys = []
    for record in (first, second):
        path = record.asset.path
        expected = record.source_fingerprints.get(str(path), {}).get('sha256')
        if record.asset.media_type == 'RAW' or not expected:
            return None
        try:
            stat = path.stat()
        except OSError:
            return None
        keys.append((path, expected, stat.st_size, stat.st_mtime_ns))
    return _check(*sorted(keys))


@lru_cache(maxsize=256)
def _check(left: tuple, right: tuple):
    try:
        with ExitStack() as stack:
            images = []
            for path, digest, _, _ in (left, right):
                fh = stack.enter_context(Path(path).open('rb'))
                if file_digest(fh, 'sha256').hexdigest() != digest:
                    return None
                fh.seek(0)
                image = stack.enter_context(Image.open(fh))
                if image.width * image.height > 40_000_000:
                    return None
                upright = stack.enter_context(ImageOps.exif_transpose(image))
                images.append(upright)
            a,b = images
            if a.size != b.size:
                return False
            for y in range(0, a.height, 96):
                box = (0, y, a.width, min(a.height, y + 96))
                rows = [np.asarray(img.crop(box).convert('RGB'), dtype=np.int16) for img in images]
                diff = np.abs(rows[0] - rows[1]).max(axis=2)
                # A localized mark or altered text can occupy very few pixels.
                if np.count_nonzero(diff >= 30) >= 3 or np.max(diff) >= 64:
                    return False
            return True
    except (OSError, ValueError, MemoryError, Image.DecompressionBombError):
        return None
