"""Evaluate a saved policy against measured evidence, after subject and duplicate analysis."""
from math import isfinite

from ..analysis import blur_threshold
from ..otis_profiles import compact_cap, less_review_v7, policy_schema
from ..models.face_observations import scene_eye_status, selected_subjects
from .static_pair import BLUR_KEY, clear_relative_blur, current_relative_blur


def finite(value):
    return type(value) in (int, float) and isfinite(value)


def _valid_subject(face, min_width=80):
    box = face.get("face_region")
    return (face.get("validity") == "VALID" and finite(face.get("face_width_px"))
            and face["face_width_px"] >= min_width and isinstance(box, (tuple, list)) and len(box) == 4
            and all(finite(v) and 0 <= v <= 1 for v in box) and min(box[2:]) > 0
            and box[0] + box[2] <= 1.000001 and box[1] + box[3] <= 1.000001)


def _affected_subjects(code, record, settings, params):
    context = record.quality_evidence.get("subject_context", {})
    if code == "BLUR":
        from ..media.subject_quality import modern_subject_quality, measured_blur_faces
        if modern_subject_quality(settings) and "subject_roles_v5" in record.quality_evidence:
            return measured_blur_faces(record, settings)
        if context.get("unmeasured_body_ids"):
            return []
    candidates = selected_subjects(record.face_evidence.get("face_observations", ()),
                                   params.get("subject_scope", "primary"), context.get("face_ids"))
    subjects = [face for face in candidates if face.get("significance") in {"SUBJECT", "PINNED"}]
    if code == "BLUR":
        threshold = blur_threshold(settings.blur_sensitivity)
        primary = max(subjects, key=lambda f: f.get("face_width_px") or 0) if subjects else None
        if (threshold is not None and primary is not None and _valid_subject(primary)
                and finite(primary.get("normalized_face_blur")) and 0 <= primary["normalized_face_blur"] < threshold):
            return [primary]
        return []
    aligned = context.get("coordinated_face_ids", ())
    return [f for f in subjects if f.get("face_id") not in aligned and _valid_subject(f, 40)
            and (all(finite(f.get(k)) for k in ("left_blink_score", "right_blink_score")) or f.get("closed_votes", 0) >= 2)
            and not (f.get("posed_closed") and params.get("allow_posed_closed_eyes", True))
            and scene_eye_status(f, settings.eye_sensitivity, settings.minimum_eye_openness,
                                 settings.studio_pitch_deg if settings.learn_preferences else None) == "CLOSED"]


def _corroborated_for_rejection(code, record, affected, settings):
    advisory = record.face_evidence.get("review_only") or any(
        value.startswith(("MODEL_REVIEW_ONLY", "MODEL_PROVIDER_UNCALIBRATED_REVIEW_ONLY",
                          "OFFICIAL_MODEL_RESEARCH_ONLY")) for value in record.diagnostics)
    if not advisory:
        return True
    selected = record.quality_evidence.get("subject_context", {}).get("face_ids", ())
    if not selected or not all(face.get("face_id") in selected for face in affected):
        return False
    if code == "BLUR":
        threshold = blur_threshold(settings.blur_sensitivity)
        return ("BLUR_SUSPECTED_GLOBAL" in record.decision.issues or "MOTION_BLUR" in record.decision.issues
                or (threshold is not None and any(finite(f.get("normalized_face_blur"))
                                                  and f["normalized_face_blur"] < .75 * threshold for f in affected)))
    # The named rule can act on a local source crop with an independent blink
    # classifier on both eyes, or a scene-matched open view of the same face.
    if code == "EYES_CLOSED" and any(face.get("closed_votes", 0) >= 2 for face in affected):
        return True
    return any(face.get("facial_measurement_version") == 3 and face.get("eye_rule") == 2
               and (face.get("measurement") == "SOURCE_CROP" or face.get("comparison_asset_id"))
               for face in affected)


def _eye_disagreement(face, settings):
    """A readable frontal face with conflicting bilateral measurements."""
    from ..face import _tau
    threshold = _tau(settings.eye_sensitivity)
    if (threshold is None or face.get("eye_status") != "UNKNOWN" or not _valid_subject(face)
            or face.get("head_direction") != "FRONT" or face.get("eye_gaze") in {"DOWN", "SIDE"}
            or not finite(face.get("normalized_face_blur")) or face["normalized_face_blur"] < .035
            or not all(face.get("visibility", {}).get(side) == "CLEAR" for side in ("left_eye", "right_eye"))):
        return False
    ears = (face.get("left_ear"), face.get("right_ear"))
    scores = (face.get("left_blink_score"), face.get("right_blink_score"))
    if not all(finite(v) for v in (*ears, *scores)):
        return False
    return ((min(ears) > settings.minimum_eye_openness and min(scores) >= threshold)
            or (max(ears) <= settings.minimum_eye_openness and max(scores) < threshold))


def _context_supports(code, record, settings, intent):
    quality = record.quality_evidence
    context = quality.get("subject_context")
    if code == "SIMILAR_REVIEW":
        return bool(quality.get("burst_v3", {}).get("review_conflict") or (context or {}).get("eye_alternative"))
    if code == "POSSIBLE_OUTSIDER":
        return quality.get("outsider_group", {}).get("status") == "CONFIRMED"
    if context is None:
        return True
    if code == "FACE_NOT_VISIBLE":
        return intent == "GROUP" and any(
            p.get("face_id") in context["body_ids"] and p.get("comparison_asset_id")
            for p in quality.get("unlocated_faces", []))
    if code not in {"FACE_REGION_UNCERTAIN", "EYE_UNCERTAIN"}:
        return True
    selected = [f for f in record.face_evidence.get("face_observations", ())
                if f.get("face_id") in context["face_ids"]]
    if code == "EYE_UNCERTAIN":
        aligned = context.get("coordinated_face_ids", ())
        return any(_eye_disagreement(f, settings) for f in selected if f.get("face_id") not in aligned)
    for face in selected:
        if face.get("manual_obstruction") in {"HAND", "FLOWERS", "FOREGROUND", "LEFT_HAIR", "RIGHT_HAIR"}:
            return True
        states = face.get("semantic_regions", {})
        if any(name in {"left_eye", "right_eye", "mouth", "nose"} and
               state.get("state") in {"HAIR_OVERLAP", "UNCERTAIN_FOREGROUND"} for name,state in states.items()):
            return True
        if intent == "GROUP" and face.get("comparison_asset_id") and any(
                v == "UNCERTAIN" for v in face.get("visibility", {}).values()):
            return True
    return False


def evidence_unknown(record, settings=None):
    quality = record.quality_evidence
    if quality.get("raw_evidence_v5", {}).get("state") in {"FAILED", "NOT_APPLICABLE"}:
        return False
    context = quality.get("subject_context")
    if context is None:
        return False
    from ..media.subject_quality import measure_subject_quality
    view = measure_subject_quality(record)
    aligned = set(context.get("coordinated_face_ids", ()))
    for key, item in view["subjects"].items():
        if item["kind"] == "body":
            if key in context.get("unmeasured_body_ids", ()) and item["eyes"]["state"] != "NOT_APPLICABLE":
                return True
            continue
        if key in aligned:
            continue
        if (settings is None or settings.blur_sensitivity) and item["focus"]["state"] == "UNKNOWN":
            return True
        if (settings is None or settings.eye_sensitivity) and item["eyes"]["state"] == "UNKNOWN":
            return True
    return False


def _image_rules(record, settings, params):
    quality, issues = record.quality_evidence, record.decision.issues
    missing = set()
    quality.pop("dark_measurement", None)
    issues.difference_update({"DARK_IMAGE", "TILT_WARNING"})
    if settings.tilt_enabled and not quality.get("subject_policy", {}).get("accept_tilt"):
        tilt = quality.get("frame_tilt") or {}
        angle = tilt.get("measured_degrees")
        from ..media.pose_warning import MIN_CONSENSUS
        confidence = tilt.get("confidence")
        if (not finite(angle) or tilt.get("abstention_reason")
                or not finite(confidence) or confidence < MIN_CONSENSUS):
            missing.add("TILT_WARNING")
        elif abs(angle) > settings.intentional_tilt_deg:
            issues.add("TILT_WARNING")
    if settings.dark_warning_enabled and quality.get("exposure"):
        exposure = quality.get("exposure") or {}
        level = params.get("dark_pixel_level", 30)
        histogram = exposure.get("luma_histogram")
        fraction = None
        if (isinstance(histogram, (list, tuple)) and len(histogram) == 256
                and all(type(count) is int and count >= 0 for count in histogram) and sum(histogram)):
            fraction = sum(histogram[:level]) / sum(histogram)
        elif level == 30:
            fraction = exposure.get("low_luma_fraction")
        quality["dark_measurement"] = dict(fraction=fraction, pixel_level=level,
                                            threshold_fraction=params.get("dark_fraction", .85))
        if not finite(fraction) or not 0 <= fraction <= 1:
            missing.add("DARK_IMAGE")
        elif fraction >= params.get("dark_fraction", .85):
            chosen = quality.get("subject_context", {}).get("face_ids", ())
            lit = any(f.get("face_id") in chosen and finite(f.get("luma")) and f["luma"] >= 60 / 255
                      for f in record.face_evidence.get("face_observations", ()))
            if lit:
                quality["dark_measurement"]["lowkey_face"] = True
            else:
                issues.add("DARK_IMAGE")
    return missing


def evaluate(record, settings):
    policy = settings.decision_policy
    if not policy or settings.workflow_version != 3:
        return
    quality = record.quality_evidence
    params = policy.get("params", {})
    rules = policy["rules"]
    static_blur = None
    if BLUR_KEY in quality:
        static_blur = current_relative_blur(record, settings)
        if static_blur is None:
            clear_relative_blur(record)
        elif "BLUR" not in record.decision.issues:
            record.decision.issues.add("BLUR")
            static_blur["added_issue"] = True
    modern = bool(policy_schema(policy))
    new_less = less_review_v7(policy)
    missing = _image_rules(record, settings, params) if record.status == "OK" else set()
    from ..core import _REVIEW_WARNINGS
    triggered = record.decision.issues.intersection(_REVIEW_WARNINGS) | missing
    from ..media.motion_blur import has_severe_raw_motion
    if has_severe_raw_motion(record, settings):
        # Keep observations separate from the legacy issue set. The outcome
        # and gallery reason read the same versioned policy result.
        triggered.add("MOTION_BLUR")
    if modern and policy["mode"] == "cautious" and evidence_unknown(record, settings):
        triggered.add("EVIDENCE_UNKNOWN")
    model_failed = modern and quality.get("raw_evidence_v5", {}).get("state") == "FAILED"
    relation = quality.get("burst_v3", {})
    if (relation.get("state") == "REVIEW" or relation.get("row_pose_alternative")
            or quality.get("subject_context", {}).get("eye_alternative")):
        triggered.add("SIMILAR_REVIEW")
    if relation.get("state") == "MOMENT":
        triggered.add("SAME_MOMENT")
    if relation.get("state") == "CONFIRMED":
        triggered.add("CONFIRMED_DUPLICATE")
    if quality.get("outsider_group", {}).get("status") == "UNCERTAIN":
        triggered.add("POSSIBLE_OUTSIDER")
    if record.status == "OK" and (settings.eye_sensitivity or settings.blur_sensitivity) and (
            record.eye_status == "UNAVAILABLE" or
            (record.face_count and not record.face_evidence.get("face_observations"))):
        triggered.add("FACE_CHECK_UNAVAILABLE")
        missing.add("FACE_MEASUREMENTS")
    if "FACE_CHECK_UNAVAILABLE" in triggered:
        missing.add("FACE_MEASUREMENTS")
    if "METRICS_CACHE_STALE_REANALYZE" in record.diagnostics:
        missing.add("STALE_MEASUREMENTS")
    intent = quality.get("subject_policy", {}).get("intent") or (
        "GROUP" if params.get("scene_intent") == "group_camera" else "NATURAL")
    entries = []
    regions = []
    for code in sorted(triggered):
        rule = rules.get(code, {"action":"reject"} if code == "CONFIRMED_DUPLICATE" else {})
        sufficient = code not in missing and _context_supports(code, record, settings, intent)
        if modern and code == "EDGE_INTRUDER":
            from ..models.edge_evidence import confirmed_intruder
            confirmed_edge = confirmed_intruder(record, settings)
            sufficient = confirmed_edge
            if policy["mode"] == "cautious" and not confirmed_edge:
                sufficient = any(e.get("version") == 1 and e.get("status") == "SUSPECT"
                                 for e in quality.get("edge_regions", ()) if isinstance(e, dict))
        if code == "MOTION_BLUR":
            limit = blur_threshold(settings.blur_sensitivity)
            shown = [f for f in record.face_evidence.get("face_observations", ())
                     if f.get("face_id") in quality.get("subject_context", {}).get("face_ids", ())]
            if limit is not None and any(_valid_subject(f) and finite(f.get("normalized_face_blur"))
                                         and f["normalized_face_blur"] >= limit for f in shown):
                sufficient = False  # a sharp main face means the streaks are background motion
        static_blur_rule = code == "BLUR" and static_blur is not None
        if static_blur_rule:
            sufficient = True
        elif code in {"BLUR", "EYES_CLOSED"}:
            affected = _affected_subjects(code, record, settings, params)
            sufficient = bool(affected)
            if rule.get("enabled", True):
                regions.extend(dict(code=code, face_id=f.get("face_id"), box=f["face_region"]) for f in affected)
        action = rule.get("action" if sufficient else "fallback", "review")
        if code == "TURNED_AWAY" and params.get("allow_group_turned_away", True):
            action = "keep"
        if action == "reject" and sufficient and code in {"BLUR", "EYES_CLOSED"} and not static_blur_rule:
            reject_affected = affected
            if code == "BLUR":
                from ..media.subject_quality import modern_subject_quality
                if modern_subject_quality(settings) and "subject_roles_v5" in quality:
                    roles = quality["subject_roles_v5"]
                    reject_affected = [f for f in affected if roles.get(f["face_id"], {}).get("role") == "PRIMARY"]
            if not reject_affected or not _corroborated_for_rejection(code, record, reject_affected, settings):
                action = "keep" if new_less else "review"
        if not sufficient and rule.get("enabled", True) and code in {"BLUR", "EYES_CLOSED"}:
            keys = ("normalized_face_blur",) if code == "BLUR" else (
                "left_ear", "right_ear", "left_blink_score", "right_blink_score", "normalized_face_blur")
            if not any(all(finite(face.get(k)) for k in keys)
                       for face in record.face_evidence.get("face_observations", ())):
                missing.add(code)
        group_only = code == "AWAY_FROM_CAMERA" or (code == "HEAD_DOWN_EYE" and policy["mode"] == "cautious")
        applies = not group_only or intent == "GROUP"
        if not applies:
            action = rule.get("fallback", "keep")
        allowed_reject = {
                "EYES_CLOSED", "BLUR", "POSSIBLE_OUTSIDER", "CONFIRMED_DUPLICATE", "SAME_MOMENT",
                "MOTION_BLUR", "DARK_IMAGE"}
        if modern and code == "EDGE_INTRUDER" and confirmed_edge:
            allowed_reject.add("EDGE_INTRUDER")
        if action == "reject" and (not sufficient or code not in allowed_reject):
            action = "keep"
        if action not in {"keep", "review", "reject", "technical"}:
            action = "review"
        entries.append(dict(code=code, action=action, sufficient=sufficient, applies=applies, enabled=rule.get("enabled", True)))
    active = [r for r in entries if r["enabled"] and r["code"] not in {"CONFIRMED_DUPLICATE", "SAME_MOMENT"}]
    meaningful = [r for r in active if r["action"] != "keep" or r["sufficient"] and r["applies"]]
    precedence = ({"keep":0,"review":1,"reject":2,"technical":3} if modern
                  else {"keep":0,"reject":1,"review":2,"technical":3})
    winner = max(meaningful, key=lambda r: precedence[r["action"]], default=None)
    action = winner["action"] if winner else "keep"
    winning = winner["code"] if winner else "NO_ISSUE"
    if action == "keep" and quality.get("subject_context", {}).get("coordinated_motion"):
        winning = "COORDINATED_POSE"
    elif winner is None and active:
        winning = "NO_CONFIRMED_DEFECT"
    band = None if new_less else quality.get("review_quota", {}).get("band")
    raw_action, raw_winning = action, winning
    if modern and band == "CAPPED" and action == "review":
        from .review_quota import protects_review
        if not protects_review(record, entries):
            action, winning = "keep", "SUSPECT_OUTSIDE_QUOTA"
    if action == "keep" and band == "REJECT":
        action, winning = "reject", "SUSPECT_REJECT"
    elif action == "keep" and band == "REVIEW":
        action, winning = "review", "SUSPECT_REVIEW"
    if model_failed:
        action, winning = "technical", "FACE_CHECK_UNAVAILABLE"
    if "STALE_MEASUREMENTS" in missing:
        action, winning = "technical", "STALE_MEASUREMENTS"
    # A manual change of representative can change which relation applies to a spare.
    def spare_action(code, default):
        rule = rules.get(code, {})
        return rule.get("action", default) if rule.get("enabled", True) else "keep"

    positive = []
    threshold = blur_threshold(settings.blur_sensitivity)
    context = quality.get("subject_context", {})
    ids = set(context.get("face_ids", ()))
    subjects = [f for f in record.face_evidence.get("face_observations", ()) if f.get("face_id") in ids]
    if (record.status == "OK" and ids and threshold is not None and not context.get("unmeasured_body_ids")
            and {f["face_id"] for f in subjects} == ids and all(
                _valid_subject(f) and finite(f.get("normalized_face_blur")) and f["normalized_face_blur"] >= threshold
                for f in subjects)):
        positive.append("SHARP_SUBJECT")
    if band in {"OUTSIDE", "CAPPED"} and action == "keep":
        positive.append("SUSPECT_OUTSIDE_QUOTA")
    if params.get("allow_posed_closed_eyes", True) and any(f.get("posed_closed") for f in subjects):
        positive.append("POSED_CLOSED_EYES")

    profile = {k: policy.get(k) for k in ("id", "version", "name", "mode", "policy_version")}
    if "less_review_policy_version" in policy:
        profile["less_review_policy_version"] = policy["less_review_policy_version"]
        profile["representative_strategy"] = params.get("representative", "quality")
    if policy.get("cautious_review_version") == 1:   # v11.19 T2
        profile["cautious_review_version"] = 1
    if policy.get("v9_recipe_version") == 1:
        profile["v9_recipe_version"] = 1
        profile["compact_shoot_cap"] = compact_cap(policy)
    if policy.get("delivery_context_version") == 1:
        from copy import deepcopy
        profile["delivery_context_version"] = 1
        profile["delivery_options"] = deepcopy(policy["delivery_options"])
        if policy.get("delivery_selector_version") in (2, 3, 4):
            profile["delivery_selector_version"] = policy["delivery_selector_version"]
            profile["variant_policy_version"] = policy.get("variant_policy_version", 0)
            profile["shoot_options"] = deepcopy(policy["shoot_options"])
    quality["policy_result"] = dict(positive_signs=positive,
        action=action, winning=winning, raw_action=raw_action, raw_winning=raw_winning, rules=entries, needs_reanalysis=sorted(missing), subject_regions=regions,
        moment_action=spare_action("SAME_MOMENT", "keep"), duplicate_action=spare_action("CONFIRMED_DUPLICATE", "reject"),
        profile=profile)
    from ..core import policy_disposition
    final, reason = policy_disposition(record.status, record.decision, quality)
    quality["policy_result"].update(final_action=final, final_reason=reason)
