"""Owner-confirmed coverage for a suggested wedding table-toast sequence."""
from __future__ import annotations

from math import isfinite
from statistics import median

from ..sources.capture_timeline import chronological_runs

TABLE_TOAST = "table_toast"
TABLE_TOAST_KEEP = "TABLE_TOAST_KEEP"
TABLE_TOAST_UNCERTAIN = "TABLE_TOAST_UNCERTAIN"
TABLE_TOAST_LEAD_DEFECT = "TABLE_TOAST_LEAD_DEFECT"
MAX_TOAST_PHOTOS = 64
MAX_GAP_SECONDS = 120
MIN_PHOTOS = 3
_RESCUABLE = {"EYES_CLOSED", "BLUR", "EDGE_INTRUDER"}
_LEAD_STATES = {"clear", "uncertain", "defect"}


def enabled_for_profile(profile):
    return (profile.get("id") == "otis" and profile.get("mode") == "less_review"
            and profile.get("delivery_selector_version") == 4)


def table_toast_marker(lead_state, *, reject_clear_defect=False):
    if lead_state not in _LEAD_STATES or type(reject_clear_defect) is not bool:
        raise ValueError("TABLE_TOAST_INVALID_EVIDENCE")
    marker = {"version": 1, "lead_state": lead_state}
    if reject_clear_defect and lead_state == "defect":
        marker["reject_clear_defect"] = True
    return marker


def toast_lead_state(quality):
    marker = quality.get(TABLE_TOAST)
    if not isinstance(marker, dict) or type(marker.get("version")) is not int or marker["version"] != 1:
        return None
    state = marker.get("lead_state")
    return state if isinstance(state, str) and state in _LEAD_STATES else None


def _face_centers(record):
    from ..models.face_identity import valid_box

    centers = []
    for face in record.face_evidence.get("face_observations", ()):
        key, box = face.get("face_id"), face.get("face_region")
        if (isinstance(key, str) and valid_box(box)
                and face.get("significance") not in ("BACKGROUND", "PICTURED")):
            x, y, w, h = box
            centers.append((key, x + w / 2, y + h / 2, w, h))
    return centers


def _lined_up(faces):
    """Check whether two shallow parallel rows can explain at least 90% of faces."""
    width = median(f[3] for f in faces)
    height = median(f[4] for f in faces)
    for slope in (-.20, -.10, 0., .10, .20):
        levels = sorted((y - slope * x, x) for _, x, y, _, _ in faces)
        rows = [frozenset(i for i in range(left, len(levels)) if levels[i][0] - low <= .65 * height)
                for left, (low, _) in enumerate(levels)]
        rows = [row for row in rows if len(row) >= 3
                and max(levels[i][1] for i in row) - min(levels[i][1] for i in row) >= max(.20, 3 * width)]
        if any(10 * len(a | b) >= 9 * len(faces) for a in rows for b in rows
               if a == b or a.isdisjoint(b)):
            return True
    return False


def central_upper_faces(record, faces=None):
    """Rank plausible standing subjects without assigning either role."""
    faces = _face_centers(record) if faces is None else faces
    if len(faces) < 4:
        return ()
    level = median(f[2] for f in faces)
    height = median(f[4] for f in faces)
    visible = [(key, abs(x - .5) + .5 * y) for key, x, y, _, _ in faces
               if .15 <= x <= .85 and y <= level - .40 * height]
    return tuple(key for key, _ in sorted(visible, key=lambda f: f[1]))


def looks_like_table_toast(record):
    context = record.quality_evidence.get("subject_context", {})
    if record.face_count < 8 or "row_ids" not in context or context["row_ids"]:
        return False
    faces = _face_centers(record)
    return (len(faces) >= 8 and not _lined_up(faces)
            and len(central_upper_faces(record, faces)) >= 2)


def suggest_table_toast(rows, settings):
    """Provide a bounded, explicit-confirmation hint from existing measurements."""
    if (settings.workflow_version != 3 or (settings.source_mode != "RAW_ONLY" and (settings.decision_policy or {}).get("raw_quality_version") != 3)
            or not enabled_for_profile(settings.decision_policy or {})):
        return []
    from .scenes import has_deliverable_source

    suggestions = []
    for run in chronological_runs(rows):
        pending = []
        previous = None
        for seconds, record in run:
            profile = record.quality_evidence.get("policy_result", {}).get("profile", {})
            eligible = (seconds is not None and record.asset.media_type == "RAW"
                        and has_deliverable_source(record) and enabled_for_profile(profile)
                        and looks_like_table_toast(record))
            if not eligible or (previous is not None and seconds - previous > MAX_GAP_SECONDS):
                if MIN_PHOTOS <= len(pending) <= MAX_TOAST_PHOTOS:
                    suggestions.append(tuple(pending))
                pending = []
            if eligible:
                pending.append(record.asset.asset_id)
            previous = seconds if eligible else None
        if MIN_PHOTOS <= len(pending) <= MAX_TOAST_PHOTOS:
            suggestions.append(tuple(pending))
    confirmed = {row.asset.asset_id for row in rows if toast_lead_state(row.quality_evidence) is not None}
    return [run for run in suggestions if confirmed.isdisjoint(run)]


def usable_faces(record):
    from ..models.face_identity import valid_box

    return {f["face_id"]: f for f in record.face_evidence.get("face_observations", ())
            if f.get("validity") == "VALID" and isinstance(f.get("face_id"), str)
            and valid_box(f.get("face_region"))}


def match_leads(anchor_ids, anchor_vectors, observation_ids, target_vectors):
    from ..models.delivery_roster import match_faces

    matches = match_faces(anchor_ids, observation_ids, anchor_vectors, target_vectors)
    return tuple(matches[k] for k in anchor_ids) if matches and all(k in matches for k in anchor_ids) else ()


def assess_leads(record, lead_ids, settings):
    from ..analysis import blur_threshold

    if len(lead_ids) != 2 or len(set(lead_ids)) != 2:
        return "uncertain"
    faces = usable_faces(record)
    if not all(key in faces for key in lead_ids):
        return "uncertain"
    rules = (settings.decision_policy or {}).get("rules", {})
    eye_rule = rules.get("EYES_CLOSED", {})
    blur_rule = rules.get("BLUR", {})
    check_eyes = bool(settings.eye_sensitivity and eye_rule.get("enabled", True))
    eye_veto = check_eyes and eye_rule.get("action") == "reject"
    blur_veto = blur_rule.get("enabled", True) and blur_rule.get("action") == "reject"
    threshold = blur_threshold(settings.blur_sensitivity) if blur_veto else None
    leads = [faces[key] for key in lead_ids]
    if any(f.get("head_direction") == "SIDE" and _number(f.get("yaw")) and abs(f["yaw"]) >= 70
           for f in leads):
        return "defect"
    if eye_veto and any(f.get("eye_status") == "CLOSED" and not f.get("posed_closed")
                        and _number(f.get("face_width_px")) and f["face_width_px"] >= 40
                        and type(f.get("closed_votes")) is int and f["closed_votes"] >= 2 for f in leads):
        return "defect"
    focus = [f.get("normalized_face_blur") for f in leads]
    if threshold is not None and any(type(v) in (int, float) and isfinite(v) and 0 <= v < .75 * threshold
                                     for v in focus):
        return "defect"
    if (any(not _number(f.get("yaw")) or abs(f["yaw"]) > 45 or f.get("head_direction") == "DOWN"
            for f in leads)
            or check_eyes and any(f.get("eye_status") not in ("OPEN", "SQUINT_SMILE") for f in leads)
            or threshold is not None and any(type(v) not in (int, float) or not isfinite(v) or v < threshold
                                              for v in focus)):
        return "uncertain"
    return "clear"


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def table_toast_disposition(action, reason, decision, quality):
    """Rescue guest-only rejects; leave manual, technical and delivery decisions intact."""
    if decision.override is not None:
        return action, reason
    state = toast_lead_state(quality)
    relation = quality.get("burst_v3", {})
    if (action == "keep" and state == "defect" and not relation.get("representative_id")
            and not quality.get("delivery_v9") and quality[TABLE_TOAST].get("reject_clear_defect") is True):
        return "reject", TABLE_TOAST_LEAD_DEFECT
    if action != "reject" or reason not in _RESCUABLE:
        return action, reason
    if state not in ("clear", "uncertain"):
        return action, reason
    if "MOTION_BLUR" in decision.issues or any(
        rule.get("code") not in _RESCUABLE and rule.get("action") == "reject"
        and rule.get("applies") and rule.get("sufficient") and rule.get("enabled")
        for rule in quality["policy_result"].get("rules", ())
    ):
        return action, reason
    return "keep", TABLE_TOAST_KEEP if state == "clear" else TABLE_TOAST_UNCERTAIN
