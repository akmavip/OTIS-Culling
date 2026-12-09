"""Source-verified static duplicates and relative focus for legacy v3 comparisons."""
from __future__ import annotations

from dataclasses import dataclass
from math import atan2, degrees, hypot, isfinite

import cv2
import numpy as np

from ..media.motion_blur import is_motion_blur
from ..sources.fingerprints import FingerprintCancelled
from .geometric_match import verify_pair_geometry
from .moments import _compare_regions, _image_agreement, _in_frame_box, _preview
from .variants import PairFinding


STATIC_BASIS = "verified_static_duplicate"
STATIC_REASON = "Ảnh tĩnh trùng nội dung và bố cục sau khi đối sánh nguồn."
BLUR_KEY = "static_relative_blur"
_GEOMETRY_BUDGET = 32
_GLOBAL_RATIO = .55
_LOCAL_RATIO = .60
_MIN_BLUR_REGIONS = 3
_BLUR_ISSUES = {"BLUR", "MOTION_BLUR", "BLUR_SUSPECTED_GLOBAL"}


def _positive(value):
    return type(value) in (float, int) and isfinite(value) and value > 0


def _scene_id(record):
    scene = record.quality_evidence.get("burst_v3", {}).get("scene_id")
    return scene if isinstance(scene, str) and scene.strip() else None


def _source_sha(record):
    value = record.source_fingerprints.get(str(record.asset.path), {}).get("sha256")
    return value if isinstance(value, str) and len(value) == 64 else None


def _static_regions(record):
    """Return no ROI or the sole weak body ROI. None means the scene is ineligible."""
    q = record.quality_evidence
    raw = q.get("raw_evidence_v5") or {}
    observation = q.get("variant_observation") or {}
    context = q.get("subject_context") or {}
    if not all(isinstance(value, dict) for value in (raw, observation, context)):
        return None
    if (record.status != "OK" or record.face_count != 0 or record.eye_status != "NO_FACE"
            or record.face_regions or record.face_evidence.get("face_observations")
            or record.asset.pair_conflict or record.asset.companions or record.asset.media_type == "RAW"
            or record.decision.issues & {"PAIR_CONFLICT", "FACE_CHECK_UNAVAILABLE", "FACE_NOT_VISIBLE",
                                         "TURNED_AWAY", "POSSIBLE_OUTSIDER", "EDGE_INTRUDER"}
            or q.get("source_requires_reanalysis") or q.get("merge_protected")
            or "METRICS_CACHE_STALE_REANALYZE" in record.diagnostics
            or raw.get("version") != 5 or raw.get("state") not in {"NOT_APPLICABLE", "UNKNOWN", "VALID"}
            or observation.get("version") != 1 or observation.get("status") != "MEASURED"
            or observation.get("diagnostic")
            or not _source_sha(record)
            or any(context.get(key) for key in ("face_ids", "body_ids", "unmeasured_body_ids", "row_ids"))
            or any(role in {"PINNED", "SUBJECT"} for role in
                   (q.get("subject_policy") or {}).get("roles", {}).values())):
        return None

    people = observation.get("people")
    if not isinstance(people, (list, tuple)) or len(people) > 1:
        return None
    unlocated = q.get("unlocated_faces") or ()
    if not isinstance(unlocated, (list, tuple)):
        return None
    if not people:
        return () if not unlocated else None
    body = people[0]
    role = (q.get("subject_roles_v5") or {}).get("body-0")
    if (not isinstance(body, dict) or not isinstance(role, dict)
            or role.get("confidence") != "LOW" or role.get("role") != "UNKNOWN"
            or role.get("supporting_signals") not in ([], ())
            or body.get("face_index") is not None or body.get("orientation") != "UNKNOWN"
            or body.get("hands")
            or any(not isinstance(item, dict) or item.get("face_id") != "body-0" or item.get("comparison_asset_id")
                   or item.get("significance") not in {"AUTO", "UNKNOWN", None}
                   for item in unlocated)):
        return None
    box = _in_frame_box(body.get("region"))
    return (box,) if box is not None else None


def _static_enabled(settings):
    policy = settings.decision_policy or {}
    rule = policy.get("rules", {}).get("CONFIRMED_DUPLICATE", {})
    return (settings.workflow_version == 3 and settings.duplicate_sensitivity > 0
            and policy.get("variant_policy_version") != 1
            and rule.get("enabled", True) and rule.get("action") == "reject")


def _blur_enabled(settings):
    rule = (settings.decision_policy or {}).get("rules", {}).get("BLUR", {})
    return settings.workflow_version == 3 and settings.blur_sensitivity > 0 and rule.get("enabled", True)


def clear_relative_blur(record):
    evidence = record.quality_evidence.pop(BLUR_KEY, None)
    if (isinstance(evidence, dict) and evidence.get("added_issue") is True
            and record.face_count == 0 and not record.face_evidence.get("face_observations")):
        # Only remove the issue owned by this patch. Face blur and motion
        # blur are independently measured and may have their own evidence.
        record.decision.issues.discard("BLUR")


def current_relative_blur(record, settings):
    evidence = record.quality_evidence.get(BLUR_KEY)
    if (not isinstance(evidence, dict) or evidence.get("version") != 1
            or evidence.get("status") != "CONFIRMED" or evidence.get("basis") != STATIC_BASIS
            or not _static_enabled(settings) or not _blur_enabled(settings) or _static_regions(record) is None
            or not _scene_id(record) or evidence.get("scene_id") != _scene_id(record)
            or evidence.get("source_sha256") != _source_sha(record)
            or evidence.get("candidate_id") != record.asset.asset_id
            or evidence.get("candidate_sharpness") != record.sharpness):
        return None
    reference = evidence.get("reference_id")
    reference_sha = evidence.get("reference_sha256")
    relative = evidence.get("relative_sharpness")
    local = evidence.get("local_median_ratio")
    regions = evidence.get("verified_regions")
    if (not isinstance(reference, str) or not reference or reference == record.asset.asset_id
            or not isinstance(reference_sha, str) or len(reference_sha) != 64
            or not _positive(evidence.get("reference_sharpness")) or not _positive(record.sharpness)
            or not _positive(relative) or relative > _GLOBAL_RATIO
            or relative != record.sharpness / evidence["reference_sharpness"]
            or type(local) not in (int, float) or not isfinite(local) or not 0 <= local <= _LOCAL_RATIO
            or type(regions) is not int or regions < _MIN_BLUR_REGIONS):
        return None
    return evidence


def _check_cancel(should_cancel):
    if should_cancel is not None and should_cancel():
        raise FingerprintCancelled()


def _registered_previews(a, b, settings, should_cancel, *, strong_fallback=False):
    _check_cancel(should_cancel)
    left = _preview(a)
    _check_cancel(should_cancel)
    right = _preview(b)
    if left is None or right is None:
        return None
    keep_framing = settings.decision_policy.get("params", {}).get("keep_wide_and_close", False)
    geometry = verify_pair_geometry(left, right, {"keep_wide_and_close": keep_framing}, should_cancel)
    minimum_overlap = .82 if strong_fallback else .88
    if (geometry["status"] != "VERIFIED"
            or min(geometry["overlap_left"], geometry["overlap_right"]) < minimum_overlap):
        return None
    if strong_fallback and (geometry["inliers"] < 100 or geometry["inlier_ratio"] < .90):
        return None
    matrix = np.asarray(geometry["transform"], dtype=np.float64)
    if matrix.shape != (2, 3) or not np.isfinite(matrix).all():
        return None
    scale = hypot(matrix[0, 0], matrix[1, 0])
    angle = degrees(atan2(matrix[1, 0], matrix[0, 0]))
    min_scale = .97 if keep_framing else .93
    if not min_scale <= scale <= 1 / min_scale or abs(angle) > 2 or np.linalg.det(matrix[:, :2]) <= 0:
        return None

    # Use the coarser subject sampling grid. The returned transform is defined
    # on the bounded preview sizes, not on the original decoded RGB arrays.
    shapes = (geometry["preview_left_shape"], geometry["preview_right_shape"])
    images = [cv2.resize(rgb, shape[::-1], interpolation=cv2.INTER_AREA)
              for rgb, shape in zip((left, right), shapes)]
    source = 1 if scale > 1 else 0
    target = 1 - source
    if source == 1:
        matrix = cv2.invertAffineTransform(matrix)
        if not np.isfinite(matrix).all():
            return None
    support = cv2.warpAffine(np.ones(shapes[source], dtype=np.float32), matrix,
                             shapes[target][::-1]) >= 1.0 - 1e-6
    images[source] = cv2.warpAffine(images[source], matrix, shapes[target][::-1])
    return images, support, matrix, shapes[source], source


def _body_matches(images, support, box, transform, before_shape):
    height, width = support.shape
    if before_shape is not None:
        ysize, xsize = before_shape
        x, y, bw, bh = box
        points = np.array([(x, y), (x + bw, y), (x, y + bh), (x + bw, y + bh)])
        mapped = (points * (xsize, ysize)) @ transform[:, :2].T + transform[:, 2]
        low = mapped.min(axis=0) / (width, height)
        high = mapped.max(axis=0) / (width, height)
        box = _in_frame_box([*map(float, low), *map(float, high - low)])
        if box is None:
            return False
    x, y, bw, bh = box
    window = support[round(y * height):round((y + bh) * height),
                     round(x * width):round((x + bw) * width)]
    if min(window.shape) < 6 or not window.all():
        return False
    evidence = _compare_regions(*images, (box, box))
    return evidence is not None and evidence[0] >= .89 and evidence[1] <= 24


def _sharpness_order(a, b, settings):
    if not _blur_enabled(settings) or not all(_positive(r.sharpness) for r in (a, b)):
        return None
    reference, candidate = (a, b) if a.sharpness > b.sharpness else (b, a)
    if (candidate.sharpness / reference.sharpness > _GLOBAL_RATIO
            or reference.decision.issues & _BLUR_ISSUES
            or (reference.quality_evidence.get("global_blur") or {}).get("status") != "OK"
            or is_motion_blur(reference.quality_evidence.get("motion_blur"))):
        return None
    return 0 if candidate is a else 1


def _verified_details(images, support, should_cancel):
    # Equal low-pass filters de-emphasize subpixel warp and focus differences
    # for content verification. Focus is measured separately on the finer band.
    filtered = [cv2.GaussianBlur(rgb, (7, 7), 1.1) for rgb in images]
    valid = cv2.erode(support.astype(np.uint8), np.ones((7, 7), np.uint8),
                      borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(bool)
    agreement = _image_agreement(*filtered, 2, support=valid)
    if agreement is None or not (agreement[0] >= .93 and agreement[1] >= .82
                                 and agreement[2] <= 24 and not agreement[3]):
        return None

    gray = [cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) for rgb in filtered]
    height, width = valid.shape
    side = 32
    quadrants = set()
    details = []
    for y in range(4, height - side - 3, side):
        _check_cancel(should_cancel)
        for x in range(4, width - side - 3, side):
            area = np.s_[y:y + side, x:x + side]
            if not valid[area].all():
                continue
            color_delta = filtered[0][area].astype(np.int16) - filtered[1][area]
            if np.max(np.abs(np.median(color_delta, axis=(0, 1)))) > 24:
                return None
            first, second = (image[area] for image in gray)
            std = (float(first.std()), float(second.std()))
            if max(std) < 7:
                continue
            if min(std) < 4:
                return None
            corr = float(np.mean((first - first.mean()) * (second - second.mean())) / (std[0] * std[1]))
            distance = first - second
            exposure = float(np.median(distance))
            residual = np.abs(distance - exposure)
            if not (corr >= .90 and abs(exposure) <= 22 and np.quantile(residual, .95) <= 22):
                return None
            # A small coherent change can be hidden by tile-wide correlation.
            if cv2.blur(residual, (5, 5)).max() > 26:
                return None
            details.append((area, std))
            quadrants.add((x + side / 2 >= width / 2, y + side / 2 >= height / 2))
    return details if len(details) >= 8 and len(quadrants) >= 3 else None


def _focus_ratios(images, details, candidate, should_cancel):
    _check_cancel(should_cancel)
    edges = [cv2.Laplacian(cv2.GaussianBlur(
        cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32), (5, 5), .75), cv2.CV_32F)
        for rgb in images]
    reference = 1 - candidate
    ratios = []
    for area, contrast in details:
        _check_cancel(should_cancel)
        energy = float(edges[reference][area].var())
        # Ignore smooth or bokeh tiles. Normalize by local contrast so that
        # exposure and interpolation differences alone are weaker evidence.
        if contrast[reference] >= 10 and energy >= 6:
            ratio = (float(edges[candidate][area].var()) / energy
                     * (contrast[reference] / contrast[candidate]) ** 2)
            if isfinite(ratio):
                ratios.append(ratio)
    return ratios


@dataclass(frozen=True)
class StaticComparison:
    blur: dict | None = None


def _measure_pair_strict(a, b, boxes, settings, should_cancel):
    try:
        registration = _registered_previews(a, b, settings, should_cancel)
        if registration is None:
            return None
        images, support, matrix, before_shape, source = registration
        for index, regions in enumerate(boxes):
            if regions:
                _check_cancel(should_cancel)
                if not _body_matches(images, support, regions[0], matrix, before_shape if index == source else None):
                    return None
        details = _verified_details(images, support, should_cancel)
    except cv2.error:
        return None
    if details is None:
        return None

    candidate_index = _sharpness_order(a, b, settings)
    if candidate_index is None:
        return StaticComparison()
    try:
        ratios = _focus_ratios(images, details, candidate_index, should_cancel)
    except cv2.error:
        return StaticComparison()
    if len(ratios) < _MIN_BLUR_REGIONS:
        return StaticComparison()
    verified = sum(ratio <= _LOCAL_RATIO for ratio in ratios)
    median = float(np.median(ratios))
    if median > _LOCAL_RATIO or verified < _MIN_BLUR_REGIONS:
        return StaticComparison()
    candidate, reference = (a, b) if candidate_index == 0 else (b, a)
    return StaticComparison(dict(
        version=1, status="CONFIRMED", basis=STATIC_BASIS, scene_id=_scene_id(candidate),
        candidate_id=candidate.asset.asset_id, source_sha256=_source_sha(candidate),
        reference_id=reference.asset.asset_id, reference_sha256=_source_sha(reference),
        reference_sharpness=reference.sharpness, candidate_sharpness=candidate.sharpness,
        relative_sharpness=candidate.sharpness / reference.sharpness,
        local_median_ratio=median, verified_regions=verified,
    ))


def _local_detail_tiles(images, support, sigma, radius, should_cancel):
    """Bidirectional small-displacement matches at a fixed sampling scale."""
    filtered = [cv2.GaussianBlur(image, (0, 0), sigma) for image in images]
    gray = [cv2.cvtColor(image, cv2.COLOR_RGB2GRAY).astype(np.float32) for image in filtered]
    valid = cv2.erode(support.astype(np.uint8), np.ones((7, 7), np.uint8),
                      borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(bool)
    height, width = valid.shape
    side = 32
    tiles = []
    for y in range(radius + 4, height - side - radius - 3, side):
        _check_cancel(should_cancel)
        for x in range(radius + 4, width - side - radius - 3, side):
            outer = np.s_[y-radius:y+side+radius, x-radius:x+side+radius]
            if not valid[outer].all():
                continue
            area = np.s_[y:y+side, x:x+side]
            first, second = (image[area] for image in gray)
            if max(first.std(), second.std()) < 7:
                continue
            if min(first.std(), second.std()) < 3:
                return None
            measurements = []
            for index in (0, 1):
                tile = gray[index][area]
                search = gray[1-index][outer]
                _, corr, _, (dx, dy) = cv2.minMaxLoc(
                    cv2.matchTemplate(search, tile, cv2.TM_CCOEFF_NORMED))
                matched = search[dy:dy+side, dx:dx+side]
                delta = tile - matched
                exposure = float(np.median(delta))
                residual = np.abs(delta - exposure)
                # Guard colour as well as gray structure. Compare matched regions,
                # not the pre-alignment pixels.
                target = np.s_[y+dy-radius:y+dy-radius+side, x+dx-radius:x+dx-radius+side]
                colour = filtered[index][area].astype(np.int16) - filtered[1-index][target]
                colour_delta = float(np.max(np.abs(np.median(colour, axis=(0, 1)))))
                measurements.append((corr, float(np.quantile(residual, .95)),
                    float(cv2.blur(residual, (5, 5)).max()), dx-radius, dy-radius,
                    float(tile.std()), float(matched.std()), abs(exposure), colour_delta))
            tiles.append((x, y, measurements))
    return tiles


def _local_detail_gate(tiles, support, *, fine):
    if tiles is None or len(tiles) < 16:
        return False
    height, width = support.shape
    if len({(x+16 >= width/2, y+16 >= height/2) for x, y, _ in tiles}) < 3:
        return False
    values = np.asarray([v for _, _, pair in tiles for v in pair])
    minimum, residual, coherent = (.85, 42, 54) if fine else (.93, 28, 40)
    return bool(np.isfinite(values).all() and np.min(values[:, 0]) >= minimum
                and np.median(values[:, 0]) >= .98 and np.max(values[:, 1]) <= residual
                and np.max(values[:, 2]) <= coherent and np.max(values[:, 7]) <= 24
                # Chromatic evidence comes from the finer match; the coarse
                # band is an independent structural (not colour) check.
                and (not fine or np.max(values[:, 8]) <= 24))


def _aligned_focus_ratios(images, tiles, candidate, should_cancel):
    reference = 1 - candidate
    gray = [cv2.cvtColor(image, cv2.COLOR_RGB2GRAY).astype(np.float32) for image in images]
    edges = [cv2.Laplacian(cv2.GaussianBlur(image, (5, 5), .75), cv2.CV_32F)
             for image in gray]
    ratios = []
    for x, y, measurements in tiles:
        _check_cancel(should_cancel)
        _, _, _, dx, dy, contrast, matched_contrast, _, _ = measurements[reference]
        area = np.s_[y:y+32, x:x+32]
        target = np.s_[y+int(dy):y+int(dy)+32, x+int(dx):x+int(dx)+32]
        energy = float(edges[reference][area].var())
        if contrast >= 10 and matched_contrast >= 3 and energy >= 6:
            ratio = float(edges[candidate][target].var()) / energy * (contrast / matched_contrast) ** 2
            if isfinite(ratio):
                ratios.append(ratio)
    return ratios


def _measure_pair_fallback(a, b, boxes, settings, should_cancel):
    """Recover static content only after the original verifier abstains.

    Strong affine evidence is required before checking independent local
    structure. Neither scene similarity alone nor focus loss proves duplication.
    """
    try:
        registration = _registered_previews(a, b, settings, should_cancel, strong_fallback=True)
        if registration is None:
            return None
        images, support, matrix, before_shape, source = registration
        # Check the broad structural agreement as well as the two local scales.
        filtered = [cv2.GaussianBlur(image, (7, 7), 1.1) for image in images]
        valid = cv2.erode(support.astype(np.uint8), np.ones((7, 7), np.uint8),
                          borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(bool)
        agreement = _image_agreement(*filtered, 2, support=valid)
        if (agreement is None or agreement[0] < .96 or agreement[1] < .80
                or agreement[2] > 24 or agreement[3]):
            return None
        # A weak body ROI must still correspond on both verified sources.
        # Suppress the fine focus differences only for this content check.
        filtered = [cv2.GaussianBlur(image, (0, 0), 1.7) for image in images]
        for index, regions in enumerate(boxes):
            if regions:
                _check_cancel(should_cancel)
                if not _body_matches(filtered, support, regions[0], matrix,
                                     before_shape if index == source else None):
                    return None
        fine = _local_detail_tiles(images, support, 1.7, 6, should_cancel)
        if not _local_detail_gate(fine, support, fine=True):
            return None
        coarse = _local_detail_tiles(images, support, 3., 8, should_cancel)
        if not _local_detail_gate(coarse, support, fine=False):
            return None
        candidate_index = _sharpness_order(a, b, settings)
        if candidate_index is None:
            return StaticComparison()
        candidate, reference = (a, b) if candidate_index == 0 else (b, a)
        # A known motion defect does not need another new reason code.
        if candidate.decision.issues & {"BLUR", "MOTION_BLUR"}:
            return StaticComparison()
        ratios = _aligned_focus_ratios(images, fine, candidate_index, should_cancel)
    except cv2.error:
        return None
    if len(ratios) < _MIN_BLUR_REGIONS:
        return StaticComparison()
    verified = sum(ratio <= _LOCAL_RATIO for ratio in ratios)
    median = float(np.median(ratios))
    if median > _LOCAL_RATIO or verified < _MIN_BLUR_REGIONS:
        return StaticComparison()
    return StaticComparison(dict(
        version=1, status="CONFIRMED", basis=STATIC_BASIS, scene_id=_scene_id(candidate),
        candidate_id=candidate.asset.asset_id, source_sha256=_source_sha(candidate),
        reference_id=reference.asset.asset_id, reference_sha256=_source_sha(reference),
        reference_sharpness=reference.sharpness, candidate_sharpness=candidate.sharpness,
        relative_sharpness=candidate.sharpness / reference.sharpness,
        local_median_ratio=median, verified_regions=verified,
    ))


def _measure_pair(a, b, boxes, settings, should_cancel):
    result = _measure_pair_strict(a, b, boxes, settings, should_cancel)
    if result is not None:
        return result
    # Geometry estimation is direction-sensitive. Choose one stable direction
    # for the fallback, independent of grouping order (not the better of two).
    if (a.asset.captured_at, a.asset.asset_id) < (b.asset.captured_at, b.asset.asset_id):
        a, b, boxes = b, a, boxes[::-1]
    return _measure_pair_fallback(a, b, boxes, settings, should_cancel)


def prioritize_static_families(families, records, settings):
    """Prefer clean reference families in a mixed-quality, entirely static scene.

    Do not change chronological ordering for ordinary scenes, disabled duplicate
    rules, uncertain people, or scenes without already defective frames.
    """
    if not _static_enabled(settings) or len(families) < 3 or any(
            _static_regions(record) is None for record in records):
        return
    clean = [family for family in families
             if all(_positive(record.sharpness) and not record.decision.issues & _BLUR_ISSUES
                    for record in family)]
    if len(clean) < 2 or not any(record.decision.issues & {"BLUR", "MOTION_BLUR"} for record in records):
        return
    families.sort(key=lambda family: (
        any(record.decision.issues & _BLUR_ISSUES for record in family),
        -float(family[0].sharpness) if _positive(family[0].sharpness) else 0.,
        family[0].asset.asset_id))


class StaticPairVerifier:
    """A bounded, per-scene cache of source comparisons and their blur evidence."""

    def __init__(self, settings, should_cancel):
        self.settings = settings
        self.should_cancel = should_cancel
        self._pairs = {}
        self._enabled = _static_enabled(settings)

    def compare(self, a, b, finding):
        if (not self._enabled or finding.state not in {"VARIANT", "REVIEW"}
                or finding.region not in {"frame", "body"}
                or finding.basis in {"source", "source_conflict", "action_conflict",
                                     "body_region_change", "body_unverified", "burst_change"}
                or a.asset.root != b.asset.root or a.asset.path.parent != b.asset.path.parent
                or not _scene_id(a) or _scene_id(a) != _scene_id(b)):
            return None
        if not all(r.asset.timestamp_confidence in {"EXIF", "PROVIDED"} and _positive(r.asset.captured_at)
                   for r in (a, b)):
            return None
        key = tuple(sorted((a.asset.asset_id, b.asset.asset_id)))
        if key not in self._pairs:
            if len(self._pairs) >= _GEOMETRY_BUDGET:
                return None
            boxes = (_static_regions(a), _static_regions(b))
            if any(box is None for box in boxes) or all(boxes):
                return None
            self._pairs[key] = _measure_pair(a, b, boxes, self.settings, self.should_cancel)
        return (PairFinding("CONFIRMED", STATIC_REASON, "frame", basis=STATIC_BASIS)
                if self._pairs[key] is not None else None)

    def publish_blur(self, records):
        by_id = {r.asset.asset_id: r for r in records}
        evidence = sorted((pair.blur for pair in self._pairs.values() if pair is not None and pair.blur),
                          key=lambda v: (-v["reference_sharpness"], v["local_median_ratio"],
                                         v["reference_id"], v["candidate_id"]))
        blurred = set()
        for measured in evidence:
            candidate = measured["candidate_id"]
            reference = measured["reference_id"]
            if candidate not in blurred and reference not in blurred:
                by_id[candidate].quality_evidence[BLUR_KEY] = dict(measured)
                blurred.add(candidate)


def manual_keep_blocks_static_merge(members):
    kept = [r for r in members if r.decision.override is True]
    if len(kept) > 1:
        return True
    if not kept:
        return False
    chosen = kept[0]
    alternatives = [r for r in members if r is not chosen and r.decision.override is not False
                    and _positive(r.sharpness) and not r.decision.issues & _BLUR_ISSUES]
    if chosen.decision.issues & {"BLUR", "MOTION_BLUR"}:
        return bool(alternatives)
    return _positive(chosen.sharpness) and any(
        chosen.sharpness / r.sharpness <= _GLOBAL_RATIO for r in alternatives
    )
