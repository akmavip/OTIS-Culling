"""Burst rule: shots taken back to back, or reframed by zoom, are the same moment unless something big changed."""
from __future__ import annotations

from math import atan2, degrees, hypot, isfinite

import cv2
import numpy as np

from .variants import PairFinding, _face, _identity, _vector_distance

EDITORIAL_BASES = frozenset({"verified_source_tiles", "burst_time", "verified_variant",
                             "verified_body_recovery", "verified_body_deduplication", "verified_body_count_v9"})
ZOOM_WINDOW_S = 10.0
WRIST = (.6, .9)
YAW = (25., 37.5)
PITCH = (15., 22.5)
SMILE = (.40, .60)
HAND = (.34, .50)
HAND_MIN_WIDTH = .03


def _gray(png):
    if not png:
        return None
    return cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)


def _source_framing_gray(record):
    # History thumbnails are lazy UI state, not a prerequisite for source evidence.
    if (record.status != "OK" or record.asset.pair_conflict or record.asset.companions
            or record.asset.media_type == "RAW" or record.quality_evidence.get("source_requires_reanalysis")
            or record.quality_evidence.get("merge_protected")
            or "PAIR_CONFLICT" in record.decision.issues
            or "METRICS_CACHE_STALE_REANALYZE" in record.diagnostics):
        return None
    from .moments import _preview

    image = _preview(record)
    if image is None:
        return None
    try:
        factor = min(1., 450 / max(image.shape[:2]))
        image = cv2.resize(image, (max(1, round(image.shape[1] * factor)),
                                   max(1, round(image.shape[0] * factor))), interpolation=cv2.INTER_AREA)
        ok, png = cv2.imencode(".png", cv2.cvtColor(image, cv2.COLOR_RGB2BGR))
        return _gray(png.tobytes()) if ok else None
    except cv2.error:
        return None


def framing_match(a, b, keep_wide_and_close=False):
    """Same framing after zoom/shift on bounded, available image evidence."""
    first, second = _gray(a.thumbnail_png), _gray(b.thumbnail_png)
    if first is None or second is None:
        # Only supplement missing thumbnails; retain existing behavior for invalid nonempty inputs.
        if first is None and not a.thumbnail_png:
            first = _source_framing_gray(a)
        if second is None and not b.thumbnail_png:
            second = _source_framing_gray(b)
        if first is None or second is None:
            return False
    measured = _framing_affine(first, second)
    if measured is None:
        return False
    matrix, count, ratio = measured
    if count < 40 or ratio < .25:
        return False
    scale = hypot(matrix[0, 0], matrix[1, 0])
    angle = degrees(atan2(matrix[1, 0], matrix[0, 0]))
    low, high = (.83, 1.2) if keep_wide_and_close else (.5, 2.)
    return low <= scale <= high and abs(angle) <= 5


def _framing_affine(first, second, *, reprojection=4.0):
    """Bounded ORB geometry shared by the legacy framing and V9 proof."""
    orb = cv2.ORB_create(1500)
    keys_a, desc_a = orb.detectAndCompute(first, None)
    keys_b, desc_b = orb.detectAndCompute(second, None)
    if desc_a is None or desc_b is None:
        return None
    matches = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(desc_a, desc_b)
    if len(matches) < 30:
        return None
    pa = np.float32([keys_a[m.queryIdx].pt for m in matches])
    pb = np.float32([keys_b[m.trainIdx].pt for m in matches])
    matrix, inliers = cv2.estimateAffinePartial2D(pa, pb, method=cv2.RANSAC, ransacReprojThreshold=reprojection)
    if matrix is None or inliers is None or not np.isfinite(matrix).all():
        return None
    count = int(inliers.sum())
    return matrix, count, count / len(matches)


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _subjects(record):
    context = record.quality_evidence.get("subject_context", {})
    body_ids, face_ids = set(context.get("body_ids", ())), set(context.get("face_ids", ()))
    people = record.quality_evidence.get("variant_observation", {}).get("people", [])
    return [p for i, p in enumerate(people)
            if f"body-{i}" in body_ids or _face(record, p).get("face_id") in face_ids]


def significant_change(a, b, *, subjects=None):
    """A big difference between two shots of the same scene, or None."""
    people_a, people_b = (_subjects(a), _subjects(b)) if subjects is None else subjects
    if len(people_a) != len(people_b):
        return PairFinding("VARIANT", "Số chủ thể ở hai tấm khác nhau.", "body", basis="burst_change")
    target = {}
    for person in people_b:
        identity = _identity(b, person)
        if identity is not None:
            target[identity] = person
    small = 0
    for idx, first in enumerate(people_a):
        identity = _identity(a, first)
        second = target.get(identity) if identity is not None else None
        if second is None:
            continue
        face_a, face_b = _face(a, first), _face(b, second)

        def finding(region, text):
            return PairFinding("VARIANT", f"Người {idx + 1} · {text}", region, idx, basis="burst_change")

        if {face_a.get("eye_status"), face_b.get("eye_status")} == {"OPEN", "CLOSED"}:
            return finding("face", "mắt mở/nhắm khác nhau.")
        deviations = []
        for key in ("15", "16"):
            deviations.append((_vector_distance(first.get("pose", {}).get(key), second.get("pose", {}).get(key)),
                               WRIST, "body", "tay đổi vị trí rõ."))
        for key, limits, text in (("yaw", YAW, "quay mặt khác hẳn."), ("pitch", PITCH, "cúi/ngẩng khác hẳn."),
                                  ("smile", SMILE, "nụ cười khác hẳn.")):
            left, right = face_a.get(key), face_b.get(key)
            deviations.append((abs(left - right) if _number(left) and _number(right) else None,
                               limits, "face", text))
        for side in ("left", "right"):
            hand_a, hand_b = (first.get("hands") or {}).get(side), (second.get("hands") or {}).get(side)
            if not hand_a or not hand_b:
                continue
            regions = (hand_a.get("region"), hand_b.get("region"))
            if all(isinstance(r, (list, tuple)) and len(r) == 4 and all(_number(v) for v in r) for r in regions) \
                    and min(r[2] for r in regions) >= HAND_MIN_WIDTH:
                deviations.append((_vector_distance(hand_a.get("shape"), hand_b.get("shape")),
                                   HAND, side + "_hand", "cử chỉ tay khác hẳn."))
        for value, (normal, large), region, text in deviations:
            if value is None:
                continue
            if value > large:
                return finding(region, text)
            if value > normal:
                small += 1
                if small >= 2:
                    return finding(region, text)
    return None


def _can_verify_missing_body(a, b, finding, change):
    if ((finding.state, finding.region, finding.basis) != ("VARIANT", "body", "body_region_change")
            or (change.state, change.region, change.basis, change.person) != ("VARIANT", "body", "burst_change", None)
            or a.asset.path.parent != b.asset.path.parent
            or a.face_count != b.face_count or a.face_count < 2):
        return False
    from .scenes import KEY

    scene = a.quality_evidence.get(KEY, {}).get("scene_id")
    if not isinstance(scene, str) or not scene.strip() or scene != b.quality_evidence.get(KEY, {}).get("scene_id"):
        return False
    for record in (a, b):
        if (record.asset.media_type == "RAW" or record.asset.companions
                or record.decision.override is not None
                or "PAIR_CONFLICT" in record.decision.issues
                or "METRICS_CACHE_STALE_REANALYZE" in record.diagnostics
                or record.quality_evidence.get("merge_protected")):
            return False
    counts = sorted(len(record.quality_evidence["variant_observation"].get("people", ())) for record in (a, b))
    return counts == [0, 1] and sorted(len(_subjects(record)) for record in (a, b)) == [0, 1]


def _verify_deduplicated_pair(a, b, finding, change, settings):
    policy = getattr(settings, "decision_policy", None) or {}
    if (getattr(settings, "workflow_version", None) != 3 or policy.get("variant_policy_version") == 1
            or (change.state, change.region, change.basis, change.person) != ("VARIANT", "body", "burst_change", None)
            or finding.basis in {"source", "source_conflict", "action_conflict"}
            or (finding.state == "VARIANT" and finding.region not in {"frame", "body"})
            or a.asset.path.parent != b.asset.path.parent
            or a.face_count != b.face_count or a.face_count < 2):
        return False
    from .scenes import KEY, has_deliverable_source

    scene = a.quality_evidence.get(KEY, {}).get("scene_id")
    if not isinstance(scene, str) or not scene.strip() or scene != b.quality_evidence.get(KEY, {}).get("scene_id"):
        return False
    if any(not has_deliverable_source(r) or r.quality_evidence.get("merge_protected")
           or r.quality_evidence.get("edge_regions") or r.decision.override is not None
           or r.asset.media_type == "RAW" or r.asset.companions for r in (a, b)):
        return False

    raw = [r.quality_evidence["variant_observation"].get("people") for r in (a, b)]
    if not all(isinstance(people, (list, tuple)) for people in raw) or sorted(map(len, raw)) != [1, 2]:
        return False
    selected = [_subjects(a), _subjects(b)]
    if list(map(len, selected)) != list(map(len, raw)):
        return False

    from .body_dedup import representative_body
    from .moments import STYLES, _bodies, _body_change, _face_change, _image_agreement, _read_preview
    from .moment_cache import compare_sources

    style = policy.get("params", {}).get("moment_style", "off")
    if style not in STYLES:
        return False
    doubled = 0 if len(raw[0]) == 2 else 1
    representative = representative_body((a, b)[doubled], selected[doubled])
    if representative is None:
        return False
    selected[doubled] = [representative]
    identity = _identity(a, selected[0][0])
    if not identity or identity != _identity(b, selected[1][0]):
        return False
    if significant_change(a, b, subjects=selected) is not None:
        return False

    body_views = []
    for record, people in zip((a, b), selected):
        bodies = _bodies(record)
        retained = next((entry for entry in bodies if entry[0] is people[0]), None)
        if retained is None or any(
                (required and not retained[1]) or (nominated and not retained[2])
                for _, required, nominated in bodies):
            return False
        body_views.append([retained])
    try:
        if _face_change(a, b, style) is not None or _body_change(a, b, style, bodies=body_views) is not None:
            return False
        _, radius, median_min, low_min = STYLES[style]
        if finding.state == "VARIANT" and finding.region == "body":
            median_min, low_min = max(.94, median_min), max(.85, low_min)
        agreement = compare_sources(a, b, _read_preview, _image_agreement, radius)
    except cv2.error:
        return False
    if agreement is None:
        return False
    median, low, color, local_change = agreement
    return median >= median_min and low >= low_min and color <= 24 and not local_change


def burst_moment(a, b, finding, settings, *, should_cancel=None):
    if finding.state in {"CONFIRMED", "MOMENT"} or finding.basis == "source_conflict":
        return finding
    if a.asset.root != b.asset.root:
        return finding
    for record in (a, b):
        if (record.asset.timestamp_confidence not in {"EXIF", "PROVIDED"}
                or not _number(record.asset.captured_at) or record.asset.captured_at <= 0
                or record.status != "OK" or record.asset.pair_conflict
                or record.quality_evidence.get("source_requires_reanalysis")
                or record.quality_evidence.get("variant_observation", {}).get("status") != "MEASURED"):
            return finding
    gap = abs(a.asset.captured_at - b.asset.captured_at)
    params = (getattr(settings, "decision_policy", None) or {}).get("params", {})
    burst_gap = params.get("burst_gap_s", 2.0)
    if gap > burst_gap:
        if not (gap <= ZOOM_WINDOW_S and framing_match(a, b, params.get("keep_wide_and_close", False))):
            return finding
    change = significant_change(a, b)
    if change is not None:
        if gap <= burst_gap and _can_verify_missing_body(a, b, finding, change):
            from .moments import _verify_missing_body_pair

            if _verify_missing_body_pair(a, b, params.get("moment_style", "off")):
                return PairFinding("MOMENT", "Đã đối sánh ảnh nguồn sau căn chỉnh; khung thân bị bỏ sót.",
                                   "frame", basis="verified_body_recovery")
        if gap <= burst_gap and _verify_deduplicated_pair(a, b, finding, change, settings):
            return PairFinding("MOMENT", "Đã xác minh khung thân nhận diện trùng và đối sánh cùng khoảnh khắc.",
                               "frame", basis="verified_body_deduplication")
        if (gap <= burst_gap and change.region == "body" and change.person is None
                and finding.basis not in {"source", "source_conflict", "action_conflict"}
                and finding.region not in {"left_hand", "right_hand"}):
            from .v9_source import body_count_recovery
            if body_count_recovery(a,b,settings,should_cancel):
                return PairFinding("MOMENT", "V9: ảnh gốc xác minh cùng người và hành động dù sai lệch số thân nhận diện.",
                                   "frame", basis="verified_body_count_v9")
        return change
    return PairFinding("MOMENT", "Chụp liền trong cùng loạt, không có thay đổi lớn.", basis="burst_time")
