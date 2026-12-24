"""Versioned thresholds for comparing measurements in their original units."""
from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite
import re


_UPPER = {
    "strict": dict(body=.26, hand=.34, smile=.25, squint=.30, ear=.075, pitch=10, yaw=13),
    "balanced": dict(body=.32, hand=.40, smile=.32, squint=.38, ear=.09, pitch=12, yaw=16),
    "compact": dict(body=.40, hand=.45, smile=.40, squint=.45, ear=.10, pitch=15, yaw=20),
}
_NEAR_RATIO = dict(body=.11 / .26, hand=.15 / .34, smile=.10 / .25, squint=.12 / .30,
                   ear=.035 / .075, pitch=4 / 10, yaw=5 / 13)


def variant_thresholds(style: str, version: int = 1) -> dict[str, float]:
    """Return a fresh upper-limit mapping; legacy/off uses its existing path."""
    if type(version) is not int or version not in (0, 1):
        raise ValueError("Unsupported variant policy version")
    if style == "off":
        return {}
    if style not in _UPPER:
        raise ValueError("Unknown moment style")
    return dict(_UPPER[style]) if version == 1 else {}


def variant_near_thresholds(style: str, version: int = 1) -> dict[str, float]:
    """Scale the former near/upper ratios using the selected preset."""
    return {name: value * _NEAR_RATIO[name]
            for name, value in variant_thresholds(style, version).items()}


_SOURCE_HASH = re.compile("[a-fA-F0-9]{64}")
_BODY_JOINTS = ("11", "12", "13", "14", "15", "16")
_FACE_METRICS = ("smile", "squint", "left_ear", "right_ear", "pitch", "yaw")
# Local corroboration and exposure gates from the approved image checks.
_LOCAL_CORRELATION = .89
_LOCAL_TAIL = 28.
_EXPOSURE_DELTA = 24.


@dataclass(frozen=True)
class PairEvidence:
    verdict: str
    reason: str
    family_status: str
    candidate_basis: str = "none"
    geometry: dict = field(default_factory=dict)
    subject_match: str = "UNKNOWN"
    changed_regions: tuple = ()
    detail_loss: tuple = ()
    coverage_gaps: tuple = ()


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _digest(record, path):
    value = record.source_fingerprints.get(str(path), {}).get("sha256")
    return value.lower() if isinstance(value, str) and _SOURCE_HASH.fullmatch(value) else None


def family_status(a, b):
    """Compare complete source-family identities, keeping RAW conflicts separate."""
    for row in (a, b):
        if (row.status != "OK" or row.asset.pair_conflict or "PAIR_CONFLICT" in row.decision.issues
                or row.quality_evidence.get("source_requires_reanalysis")
                or "METRICS_CACHE_STALE_REANALYZE" in row.diagnostics):
            return "UNVERIFIED"
    left, right = (_digest(row, row.asset.path) for row in (a, b))
    companions = [
        [(path.suffix.lower(), _digest(row, path)) for path in row.asset.companions]
        for row in (a, b)
    ]
    if not left or not right or any(digest is None for family in companions for _, digest in family):
        return "UNVERIFIED"
    if left == right:
        if sorted(companions[0]) != sorted(companions[1]):
            return "SOURCE_CONFLICT"
        if a.asset.path.suffix.lower() == b.asset.path.suffix.lower():
            return "EXACT"
        return "UNVERIFIED"
    return "MATCHABLE"


def _measured_subjects(record):
    quality = record.quality_evidence
    observation = quality.get("variant_observation", {})
    context = quality.get("subject_context")
    if observation.get("status") != "MEASURED" or not isinstance(context, dict):
        return None
    faces = record.face_evidence.get("face_observations", [])
    people = observation.get("people", [])
    selected_faces = set(context.get("face_ids", ()))
    selected_bodies = set(context.get("body_ids", ()))
    if not selected_faces and not selected_bodies:
        return {} if not people and not faces and record.eye_status == "NO_FACE" else None

    by_face = {}
    tracked = {}
    for index, body in enumerate(people):
        face_index = body.get("face_index")
        body_id = f"body-{index}"
        face = faces[face_index] if type(face_index) is int and 0 <= face_index < len(faces) else {}
        face_id = face.get("face_id")
        if body_id not in selected_bodies and face_id not in selected_faces:
            continue
        identity = face.get("scene_person_id")
        if (not identity or face.get("match_confidence") != "HIGH" or face.get("validity") != "VALID"
                or face.get("significance") in {"BACKGROUND", "PICTURED"}
                or identity in tracked or face_id in by_face):
            return None
        tracked[identity] = (face, body)
        by_face[face_id] = body_id
    if not selected_faces <= by_face.keys() or not selected_bodies <= set(by_face.values()):
        return None
    return tracked or None


def matched_subjects(a, b):
    """Require full, positive high-confidence subject correspondence."""
    left, right = _measured_subjects(a), _measured_subjects(b)
    if left is None or right is None or left.keys() != right.keys():
        return None
    return {identity:(left[identity], right[identity]) for identity in sorted(left)}


def _local_state(measurement):
    if not isinstance(measurement, dict) or measurement.get("status") != "MEASURED":
        return "UNKNOWN"
    corr, tail, exposure = (measurement.get(key) for key in ("corr", "tail", "exposure_delta"))
    if not (all(_number(v) for v in (corr, tail, exposure))
            and -1 <= corr <= 1 and 0 <= tail and 0 <= exposure <= _EXPOSURE_DELTA):
        return "UNKNOWN"
    return "CHANGED" if corr < _LOCAL_CORRELATION or tail > _LOCAL_TAIL else "ALIGNED"


def _signals(left, right):
    from .variants import _vector_distance

    face_a, body_a = left
    face_b, body_b = right
    poses = (body_a.get("pose", {}), body_b.get("pose", {}))
    joints = {key:_vector_distance(poses[0].get(key), poses[1].get(key)) for key in _BODY_JOINTS}
    missing_joints = [key for key, distance in joints.items() if distance is None]
    # The observed maximum is a lower bound when some joints are missing.
    observed = (distance for distance in joints.values() if distance is not None)
    body = {"body": max(observed, default=None)}
    channels = {"body": body}
    for side in ("left", "right"):
        a, b = body_a.get("hands", {}).get(side), body_b.get("hands", {}).get(side)
        ambiguous = any(person.get("hand_state", {}).get(side) == "ambiguous" for person in (body_a, body_b))
        if a or b or ambiguous:
            channels[side + "_hand"] = {"hand":_vector_distance(a.get("shape"), b.get("shape")) if a and b else None}
    face = {}
    different_eyes = {face_a.get("eye_status"), face_b.get("eye_status")} == {"OPEN", "CLOSED"}
    posed_a, posed_b = (bool(current.get("posed_closed")) for current in (face_a, face_b))
    if posed_a != posed_b:
        face["posed_closed"] = True
    # The eyeSquint score can also describe the ordinary lid closure itself.
    ordinary_eye_change = different_eyes and not (posed_a or posed_b)
    for key in _FACE_METRICS:
        if ordinary_eye_change and key in {"left_ear", "right_ear", "squint"}:
            continue
        a, b = face_a.get(key), face_b.get(key)
        face[key] = abs(a - b) if _number(a) and _number(b) else None
    channels["face"] = face
    return channels, missing_joints


def assess_meaningful_change(a, b, settings, *, geometry=None):
    """Use one authority for pair evidence, with no timestamp-only promotion.

    Geometry is source-verified scene alignment, augmented by per-subject ROI
    measurements under ``regions[scene_person_id][region]`` from the same images.
    It supplies visual corroboration after participant association.
    """
    family = family_status(a, b)
    if family == "EXACT":
        return PairEvidence("EXACT", "source_family_exact", family, "source")
    if family != "MATCHABLE":
        return PairEvidence("AMBIGUOUS", "source_family_unavailable", family)
    if a.asset.root != b.asset.root:
        return PairEvidence("AMBIGUOUS", "different_source_scope", family)
    params = (settings.decision_policy or {}).get("params", {})
    style = params.get("moment_style", "off")
    limits, near = variant_thresholds(style), variant_near_thresholds(style)
    if not limits:
        return PairEvidence("AMBIGUOUS", "variant_policy_disabled", family)
    pairs = matched_subjects(a, b)
    if pairs is None:
        return PairEvidence("AMBIGUOUS", "subject_correspondence_unknown", family)
    match = "VERIFIED" if pairs else "OBJECT_ONLY"
    geometry = geometry or {}
    geometry_summary = {key:geometry[key] for key in (
        "status", "method", "reason", "inliers", "inlier_ratio", "overlap_left",
        "overlap_right", "reprojection_error", "transform", "sift_budget_exhausted") if key in geometry}
    if geometry.get("status") != "VERIFIED":
        return PairEvidence("AMBIGUOUS", "geometry_unverified", family, "visual_candidate", geometry_summary, match)
    if not pairs:
        verdict = "REPLACEABLE" if geometry.get("object_detail_verified") is True else "AMBIGUOUS"
        return PairEvidence(verdict, "object_detail", family, "verified_geometry", geometry_summary, match)

    unresolved = False
    changes = []
    detail_loss = []
    coverage_gaps = []
    for identity, (left, right) in pairs.items():
        domains = set()
        visuals = set()
        regions = geometry.get("regions", {}).get(identity, {})
        channels, missing_joints = _signals(left, right)
        for region, signals in channels.items():
            roi = regions.get(region)
            local = _local_state(roi)
            if isinstance(roi, dict) and roi.get("detail_loss"):
                detail_loss.append(dict(subject=identity, region=region, evidence=roi["detail_loss"]))
            exceeded = []
            uncertain = []
            for metric, value in signals.items():
                if value is None:
                    uncertain.append(metric)
                    continue
                threshold = "ear" if metric.endswith("_ear") else metric
                if metric == "posed_closed" or value > limits[threshold]:
                    exceeded.append(dict(metric=metric, delta=value))
                elif value > near[threshold] and local != "ALIGNED":
                    uncertain.append(metric)
            if exceeded:
                domains.add("hand" if region.endswith("_hand") else region)
                changes.append(dict(subject=identity, region=region, metrics=exceeded, image=local))
                if local == "CHANGED":
                    visuals.add(region)
            elif local == "CHANGED":
                changes.append(dict(subject=identity, region=region, metrics=[], image=local))
            incomplete_body = region == "body" and bool(missing_joints)
            if local != "ALIGNED" or uncertain or incomplete_body:
                detail_reason = ("roi_missing" if not isinstance(roi, dict) else
                                 "exposure_or_invalid_metrics" if roi.get("status") == "MEASURED" and local == "UNKNOWN"
                                 else roi.get("reason", local))
                gap = dict(subject=identity, region=region, metrics=uncertain,
                           image=local, image_reason=detail_reason)
                if incomplete_body:
                    gap["missing_joints"] = missing_joints
                coverage_gaps.append(gap)
            unresolved |= bool(uncertain or exceeded) or local != "ALIGNED" or incomplete_body
        if visuals or len(domains) >= 2:
            return PairEvidence("DISTINCT", "corroborated_subject_change", family, "verified_geometry",
                                geometry_summary, match, tuple(changes), tuple(detail_loss), tuple(coverage_gaps))
    verdict = "AMBIGUOUS" if unresolved else "REPLACEABLE"
    reason = "unresolved_subject_change" if unresolved else "aligned_subjects_and_action"
    return PairEvidence(verdict, reason, family, "verified_geometry", geometry_summary, match,
                        tuple(changes), tuple(detail_loss), tuple(coverage_gaps))
