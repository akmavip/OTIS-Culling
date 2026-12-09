"""Automatic coverage rescue for banquet table photos (v11.5).

Plan: docs/superpowers/plans/2026-12-06-otis-v11-5-table-coverage-rescue/

Rescue-only feature (v11.6). A photo is first identified as a banquet table photo
from face geometry (many faces, strong near/far size ratio, faces spread
over depth layers); only then are time clusters computed over table
photos. Every table photo rejected only for a rescuable defect
(EYES_CLOSED, BLUR or EDGE_INTRUDER, no MOTION_BLUR) is raised to review:
v11.6 calibration proved no available signal (face-layout geometry,
SFace vectors, interleaving photos) can verify that a sibling keep covers
the same table, so a sibling keep no longer blocks rescue. A frame-edge
person confirmed to be a guest of the same table cluster — by face-vector
match, or by holding the same corner across >= 2 sibling photos — no
longer causes an EDGE_INTRUDER reject.

This module never rejects anything and never touches measurements: it
records a marker in quality_evidence and core.policy_disposition applies
it. Identity (SFace) is supporting evidence only; when vectors or
matches are unavailable every identity-dependent step abstains.
"""
from __future__ import annotations

from hashlib import sha256
from math import isfinite

TABLE_COVERAGE = "table_coverage"
TABLE_COVERAGE_REVIEW = "TABLE_COVERAGE_REVIEW"
TABLE_COVERAGE_GUEST_EDGE = "TABLE_COVERAGE_GUEST_EDGE"

# Detector constants calibrated at plan gate G1 on run 2f404027 payloads:
# banquet tables show face-width ratio >= 1.35 and center-y spread >= 0.20,
# while standing groups sit at ratio ~1.15-1.31 and center-y spread <= 0.15.
MIN_FACES = 6
MIN_SIZE_RATIO = 1.35
MIN_CENTER_Y_SPREAD = 0.20
MIN_CENTER_X_SPREAD = 0.40
MAX_GAP_SECONDS = 120
BRIDGE_GAP_SECONDS = 240
BRIDGE_MIN_SHARED_PERSONS = 2
MAX_CLUSTER_PHOTOS = 6
MAX_CLUSTER_SPAN_SECONDS = 180
_RESCUABLE = {"EYES_CLOSED", "BLUR", "EDGE_INTRUDER"}
GROUP_EDGE = "group_edge_review"
GROUP_EDGE_REVIEW = "GROUP_EDGE_REVIEW"
MIN_GROUP_FACES = 3
STABILITY_MIN_SIBLINGS = 2
STABILITY_MAX_DCX = 0.12
STABILITY_MAX_DCY = 0.15
STABILITY_MAX_DW = 0.03


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def face_geometry(record):
    """(face_id, cx, cy, w, h, face) for usable faces of one record."""
    from ..models.face_identity import valid_box

    out = []
    for face in record.face_evidence.get("face_observations", ()):
        box = face.get("face_region")
        if face.get("validity") != "VALID" or not valid_box(box):
            continue
        if face.get("significance") in ("BACKGROUND", "PICTURED"):
            continue
        x, y, w, h = box
        out.append((face.get("face_id"), x + w / 2, y + h / 2, w, h, face))
    return out


def is_table_photo(record, geometry=None):
    faces = face_geometry(record) if geometry is None else geometry
    if len(faces) < MIN_FACES:
        return False
    widths = []
    for _, _, _, _, _, face in faces:
        width = face.get("face_width_px")
        widths.append(width if _number(width) and width > 0 else None)
    if any(w is None for w in widths):
        widths = [f[3] * 1000 for f in faces]
    if not widths or min(widths) <= 0 or max(widths) / min(widths) < MIN_SIZE_RATIO:
        return False
    xs = [f[1] for f in faces]
    ys = [f[2] for f in faces]
    return (max(xs) - min(xs) >= MIN_CENTER_X_SPREAD
            and max(ys) - min(ys) >= MIN_CENTER_Y_SPREAD)


def _sufficient_reject_rules(record):
    result = record.quality_evidence.get("policy_result") or {}
    return [rule for rule in result.get("rules", ())
            if rule.get("applies") and rule.get("sufficient") and rule.get("enabled")
            and rule.get("action") == "reject"]


def _rescuable_candidate(record, base_reason):
    if base_reason not in _RESCUABLE or "MOTION_BLUR" in record.decision.issues:
        return False
    rules = _sufficient_reject_rules(record)
    return bool(rules) and all(rule.get("code") in _RESCUABLE for rule in rules)


def _vectors(identity_run, record, cache, face_ids=None):
    if identity_run is None:
        return {}
    key = (record.asset.asset_id, None if face_ids is None else frozenset(face_ids))
    if key in cache:
        return cache[key]
    from ..sources.fingerprints import FingerprintCancelled

    try:
        result = identity_run.collect(record, requested_face_ids=face_ids) or {}
    except FingerprintCancelled:
        raise
    except Exception:
        result = {}
    cache[key] = result
    return result


def _matches(identity_run, left_record, right_record, cache, left_ids=None):
    left = _vectors(identity_run, left_record, cache, left_ids)
    right = _vectors(identity_run, right_record, cache)
    if not left or not right:
        return {}
    left = {k: v for k, v in left.items() if left_ids is None or k in left_ids}
    if not left:
        return {}
    from ..models.delivery_roster import match_faces

    return match_faces(list(left), list(right), left, right) or {}


def _shared_persons(identity_run, a, b, cache):
    return len(_matches(identity_run, a, b, cache))


def _split_large(group):
    if (len(group) <= MAX_CLUSTER_PHOTOS
            and group[-1][0] - group[0][0] <= MAX_CLUSTER_SPAN_SECONDS):
        return [group]
    gaps = [(group[i + 1][0] - group[i][0], i) for i in range(len(group) - 1)]
    _, cut = max(gaps)
    return _split_large(group[:cut + 1]) + _split_large(group[cut + 1:])


def _clusters(records, identity_run, cache):
    from ..sources.capture_timeline import chronological_runs

    clusters = []
    for run in chronological_runs(records):
        tables = [(seconds, record) for seconds, record in run
                  if seconds is not None and is_table_photo(record)]
        groups, current, previous = [], [], None
        for item in tables:
            seconds = item[0]
            if previous is not None and seconds - previous > MAX_GAP_SECONDS:
                bridged = (seconds - previous <= BRIDGE_GAP_SECONDS and current
                           and _shared_persons(identity_run, current[-1][1],
                                               item[1], cache) >= BRIDGE_MIN_SHARED_PERSONS)
                if not bridged:
                    groups.append(current)
                    current = []
            current.append(item)
            previous = seconds
        if current:
            groups.append(current)
        for group in groups:
            clusters.extend(_split_large(group))
    return clusters


def _edge_face_ids(record):
    ids = []
    quality = record.quality_evidence
    faces = record.face_evidence.get("face_observations", ())
    people = (quality.get("variant_observation") or {}).get("people", ())
    for entry in quality.get("edge_regions", ()):
        if entry.get("code") != "EDGE_INTRUDER" or entry.get("status") != "CONFIRMED":
            continue
        if entry.get("region") == "face":
            ids.append(entry.get("object_id"))
        elif entry.get("region") == "body":
            key = entry.get("object_id")
            index = None
            if isinstance(key, str) and key.startswith("body-"):
                try:
                    index = int(key[5:])
                except ValueError:
                    index = None
            if index is not None and 0 <= index < len(people):
                face_index = people[index].get("face_index")
                if type(face_index) is int and 0 <= face_index < len(faces):
                    ids.append(faces[face_index].get("face_id"))
    return [i for i in ids if isinstance(i, str) and i]


def _edge_face_box(record):
    """(cx, cy, w) of the first CONFIRMED edge face, else None."""
    ids = _edge_face_ids(record)
    if not ids:
        return None
    by_id = {fid: (cx, cy, w) for fid, cx, cy, w, _, _ in face_geometry(record)}
    for fid in ids:
        if fid in by_id:
            return by_id[fid]
    return None


def _edge_stable(record, siblings):
    """True when the edge face sits at the same corner in >= 2 siblings.

    Box-geometry guest evidence (v11.6 CAL-4). No SFace vectors needed:
    a passerby does not hold the same corner, size and height across
    several photos of one table visit.
    """
    box = _edge_face_box(record)
    if box is None:
        return False
    cx, cy, w = box
    confirmed = 0
    for sibling in siblings:
        if sibling is record:
            continue
        for _, sx, sy, sw, _, _ in face_geometry(sibling):
            if (abs(sx - cx) <= STABILITY_MAX_DCX
                    and abs(sy - cy) <= STABILITY_MAX_DCY
                    and abs(sw - w) <= STABILITY_MAX_DW):
                confirmed += 1
                break
        if confirmed >= STABILITY_MIN_SIBLINGS:
            return True
    return False


def _guest_confirmed(record, siblings, identity_run, cache):
    if _edge_stable(record, siblings):
        return True
    edge_ids = _edge_face_ids(record)
    if not edge_ids or identity_run is None:
        return False
    mine = _vectors(identity_run, record, cache, frozenset(edge_ids))
    mine = {k: v for k, v in mine.items() if k in edge_ids}
    if len(mine) != len(set(edge_ids)):
        return False
    for sibling in siblings:
        if sibling is record:
            continue
        matches = _matches(identity_run, record, sibling, cache,
                           left_ids=frozenset(edge_ids))
        if matches and all(k in matches for k in mine):
            return True
    return False


def _mark(record, cluster_id, role):
    record.quality_evidence[TABLE_COVERAGE] = {
        "version": 1, "cluster": cluster_id, "role": role}


def apply_table_coverage(records, settings, identity_run=None):
    """Album-level rescue pass; returns a small summary dict.

    Runs at the end of DuplicateService.apply_groups so fresh analysis
    and reclassification share one behaviour. Stale markers are stripped
    first, so the pass is idempotent and base dispositions are computed
    with markers absent. Since v11.6 the rescue is per-photo: every table
    photo rejected only for a rescuable defect is raised to review, and
    group photos (non-table, >= 3 faces) rejected only for EDGE_INTRUDER
    are raised to review as well.
    """
    summary = {"clusters": 0, "rescued": [], "guest_edge": [], "group_edge": []}
    for record in records:
        record.quality_evidence.pop(TABLE_COVERAGE, None)
        record.quality_evidence.pop(GROUP_EDGE, None)
    if getattr(settings, "workflow_version", 2) != 3:
        return summary
    from .table_toast import enabled_for_profile

    if not enabled_for_profile(settings.decision_policy or {}):
        return summary
    from ..core import policy_disposition

    cache = {}
    base = {}
    for record in records:
        profile = (record.quality_evidence.get("policy_result") or {}).get("profile", {})
        if enabled_for_profile(profile):
            base[record.asset.asset_id] = policy_disposition(
                record.status, record.decision, record.quality_evidence)
    clusters = _clusters(records, identity_run, cache)
    summary["clusters"] = len(clusters)
    for cluster in clusters:
        members = [record for _, record in cluster
                   if record.asset.asset_id in base]
        if not members:
            continue
        cluster_id = "tc-" + sha256(
            "|".join(sorted(r.asset.asset_id for r in members)).encode()).hexdigest()[:12]
        for record in members:
            _mark(record, cluster_id, "member")
        actions = {r.asset.asset_id: base[r.asset.asset_id] for r in members}
        for record in members:
            action, reason = actions[record.asset.asset_id]
            if (action == "reject" and reason == "EDGE_INTRUDER"
                    and _rescuable_candidate(record, reason)
                    and len(_sufficient_reject_rules(record)) == 1
                    and _guest_confirmed(record, members, identity_run, cache)):
                _mark(record, cluster_id, "guest_edge")
                actions[record.asset.asset_id] = ("keep", TABLE_COVERAGE_GUEST_EDGE)
                summary["guest_edge"].append(record.asset.asset_id)
        for record in members:
            action, reason = actions[record.asset.asset_id]
            if action == "reject" and _rescuable_candidate(record, reason):
                _mark(record, cluster_id, "rescued")
                actions[record.asset.asset_id] = ("review", TABLE_COVERAGE_REVIEW)
                summary["rescued"].append(record.asset.asset_id)
    for record in records:
        if TABLE_COVERAGE in record.quality_evidence:
            continue
        asset_id = record.asset.asset_id
        if asset_id not in base:
            continue
        action, reason = base[asset_id]
        if action != "reject" or reason != "EDGE_INTRUDER":
            continue
        if len(_sufficient_reject_rules(record)) != 1:
            continue
        if len(face_geometry(record)) < MIN_GROUP_FACES:
            continue
        record.quality_evidence[GROUP_EDGE] = {"version": 1, "role": "review"}
        summary["group_edge"].append(asset_id)
    for record in records:
        marker = record.quality_evidence.get(TABLE_COVERAGE)
        group = record.quality_evidence.get(GROUP_EDGE)
        result = record.quality_evidence.get("policy_result")
        if not isinstance(result, dict):
            continue
        if isinstance(marker, dict) and marker.get("role") in ("rescued", "guest_edge"):
            action, reason = policy_disposition(
                record.status, record.decision, record.quality_evidence)
            result.update(final_action=action, final_reason=reason)
        elif isinstance(group, dict) and group.get("role") == "review":
            action, reason = policy_disposition(
                record.status, record.decision, record.quality_evidence)
            result.update(final_action=action, final_reason=reason)
    try:
        from ..diagnostics import timing

        timing.mark("TABLE_COVERAGE", clusters=summary["clusters"],
                    rescued=len(summary["rescued"]), guest_edge=len(summary["guest_edge"]),
                    group_edge=len(summary["group_edge"]))
    except Exception:
        pass
    return summary
