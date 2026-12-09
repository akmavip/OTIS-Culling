"""Risk-scored Review quota (spec 7.2): keep frames with weak evidence of a defect inside a fixed budget."""
from __future__ import annotations

from math import isfinite

RISK_REJECT = 80


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def face_risk(face, settings):
    params = (getattr(settings, "decision_policy", None) or {}).get("params", {})
    if face.get("posed_closed") is True and params.get("allow_posed_closed_eyes", True):
        return 0
    from .. import analysis
    from ..face import _tau
    tau = _tau(settings.eye_sensitivity)
    limit = analysis.blur_threshold(settings.blur_sensitivity)
    score = 0
    left, right = face.get("left_blink_score"), face.get("right_blink_score")
    if tau is not None and _number(left) and _number(right):
        closed = (left >= tau) + (right >= tau)
        score += 40 if closed == 2 else 20 if closed == 1 else 0
    blink_left, blink_right = face.get("eye_blink_left"), face.get("eye_blink_right")
    if _number(blink_left) and _number(blink_right) and min(blink_left, blink_right) >= 0.5:
        score += 15
    baseline, ear_left, ear_right = face.get("open_ear_baseline"), face.get("left_ear"), face.get("right_ear")
    if _number(baseline) and baseline > 0 and _number(ear_left) and _number(ear_right) \
            and min(ear_left, ear_right) < 0.65 * baseline:
        score += 25
    if face.get("head_direction") in {"SIDE", "DOWN"} or face.get("eye_gaze") in {"SIDE", "DOWN"}:
        score += 15
    blur = face.get("normalized_face_blur")
    width = face.get("face_width_px")
    if (_number(width) and width < 80) or (limit is not None and _number(blur) and blur < 1.2 * limit):
        score += 10
    visibility = face.get("visibility") or {}
    if "UNCERTAIN" in (visibility.get("left_eye"), visibility.get("right_eye")):
        score += 10
    if face.get("eye_status") == "SQUINT_SMILE":
        score = max(0, score - 40)
    return min(100, score)


def quota_strategy(settings):
    from ..otis_profiles import less_review_v7, policy_schema
    policy = getattr(settings, "decision_policy", None) or {}
    if getattr(settings, "workflow_version", None) == 3 and less_review_v7(policy):
        return "none"
    if not policy_schema(policy):
        return "soft"
    return {"standard": "hard", "cautious": "none"}.get(policy.get("mode"), "soft")


def photo_risk(record, settings):
    chosen = set(record.quality_evidence.get("subject_context", {}).get("face_ids", ()))
    faces = [f for f in record.face_evidence.get("face_observations", ())
             if f.get("face_id") in chosen and f.get("significance") in {"SUBJECT", "PINNED"}]
    score = max((face_risk(f, settings) for f in faces), default=0)
    from ..otis_profiles import policy_schema
    if not policy_schema(settings.decision_policy) and {"EDGE_INTRUDER", "POSSIBLE_OUTSIDER"} & record.decision.issues:
        score += 30
    return min(100, score)


def review_priority(record, settings):
    from ..otis_profiles import policy_schema
    risk = photo_risk(record, settings)
    if policy_schema(settings.decision_policy) and {"EDGE_INTRUDER", "POSSIBLE_OUTSIDER"} & record.decision.issues:
        risk += 30
    return min(100, risk)


# A confirmed local defect that the configured rule sends to Review is not
# a weak suspicion. In particular, secondary-subject blur is protected.
PROTECTED_DEFECTS = frozenset({"BLUR", "EYES_CLOSED", "MOTION_BLUR", "DARK_IMAGE",
                              "POSSIBLE_OUTSIDER", "EDGE_INTRUDER"})


def protects_review(record, rules):
    return (record.decision.override is not None
            or bool(record.quality_evidence.get("merge_protected"))
            or any(r.get("code") in PROTECTED_DEFECTS and r.get("enabled")
                   and r.get("sufficient") and r.get("applies") and r.get("action") == "review"
                   for r in rules))


def _resolve(records, settings):
    from .decision_policy import evaluate
    from .scenes import KEY, resolve_set
    grouped = {}
    for row in records:
        rel = row.quality_evidence.get(KEY, {})
        if rel.get("set_id"):
            grouped.setdefault(rel["set_id"], []).append(row)
    for key in sorted(grouped):
        members = grouped[key]
        for row in members:
            result = row.quality_evidence.get("policy_result", {})
            row.quality_evidence[KEY]["representative_eligible"] = result.get("action") == "keep"
        resolve_set(members)
        for row in members:
            evaluate(row, settings)


def _hard_quota(records, ok, settings):
    from ..core import disposition
    from .decision_policy import evaluate
    limit = len(ok) // 10  # Standard is fixed 10%, not a personal setting.
    protected = [r for r in ok if disposition(r) == "review"
                 and protects_review(r, r.quality_evidence["policy_result"]["rules"])]
    candidates = []
    for r in ok:
        action = disposition(r)
        result = r.quality_evidence["policy_result"]
        if protects_review(r, result["rules"]):
            continue
        priority = review_priority(r, settings)
        if action == "review" or (action == "keep" and result["action"] == "keep" and priority > 0):
            candidates.append((action == "review", priority, r))
    candidates.sort(key=lambda item: (-int(item[0]), -item[1], item[2].asset.asset_id))
    capacity = max(0, limit - len(protected))
    for i, (_, priority, r) in enumerate(candidates):
        result = r.quality_evidence["policy_result"]
        r.quality_evidence["review_quota"] = {
            "risk": photo_risk(r, settings), "priority": priority,
            "original_reasons": sorted({result["winning"]} | set(r.decision.issues)),
            "band": "REVIEW" if i < capacity else "CAPPED"}
        evaluate(r, settings)
    _resolve(records, settings)
    # A group may change representative after allocation. Only cap a newly
    # exposed, genuinely weak review. Never turn a confirmed defect into KEEP.
    reviews = [r for r in ok if disposition(r) == "review"]
    excess = max(0, len(reviews) - limit)
    if excess:
        weak = [r for r in reviews if not protects_review(r, r.quality_evidence["policy_result"]["rules"])]
        weak.sort(key=lambda r: (review_priority(r, settings), r.asset.asset_id), reverse=False)
        for r in weak[:excess]:
            result = r.quality_evidence["policy_result"]
            r.quality_evidence["review_quota"] = {
                "risk": photo_risk(r, settings), "priority": review_priority(r, settings),
                "original_reasons": sorted({result["winning"]} | set(r.decision.issues)),
                "band": "CAPPED"}
            evaluate(r, settings)
        _resolve(records, settings)
    review_count = sum(disposition(r) == "review" for r in ok)
    protected_count = sum(disposition(r) == "review" and
                          protects_review(r, r.quality_evidence["policy_result"]["rules"]) for r in ok)
    overflow = sum(r.quality_evidence.get("review_quota", {}).get("band") == "CAPPED" for r in ok)
    report = dict(limit=limit, valid_count=len(ok), review_count=review_count,
                  protected_review=protected_count, overflow=overflow,
                  conflict=review_count > limit,
                  status="QUOTA_CONFLICT" if review_count > limit else "OK")
    for r in ok:
        r.quality_evidence["quota_report"] = dict(report)
    return report


def apply_review_quota(records, settings):
    from ..core import disposition
    from .decision_policy import evaluate
    if settings.workflow_version != 3 or not settings.decision_policy:
        return
    percent = settings.decision_policy.get("params", {}).get("review_quota_percent", 10)
    for record in records:
        record.quality_evidence.pop("review_quota", None)
        record.quality_evidence.pop("quota_report", None)
    ok = [r for r in records if r.status == "OK" and r.quality_evidence.get("policy_result")]
    for record in ok:
        evaluate(record, settings)
    strategy = quota_strategy(settings)
    if strategy in ("hard", "none"):
        _resolve(records, settings)
        if strategy == "none":
            return
        return _hard_quota(records, ok, settings)
    eligible = [r for r in ok if r.decision.override is None and not r.quality_evidence.get("merge_protected")
                and disposition(r) == "keep" and r.quality_evidence["policy_result"]["action"] == "keep"]
    scored = [(photo_risk(r, settings), review_priority(r, settings), r) for r in eligible]
    scored = [(risk, priority, r) for risk, priority, r in scored if priority > 0]
    already = sum(disposition(r) == "review" for r in ok)
    capacity = max(0, int(len(ok) * percent / 100) - already)
    rest = sorted(((risk, priority, r) for risk, priority, r in scored if risk < RISK_REJECT),
                  key=lambda item: (-item[1], item[2].asset.asset_id))
    for risk, priority, record in scored:
        record.quality_evidence["review_quota"] = {"risk": risk, "band": "REJECT" if risk >= RISK_REJECT else None}
    for position, (risk, priority, record) in enumerate(rest):
        record.quality_evidence["review_quota"]["band"] = "REVIEW" if position < capacity else "OUTSIDE"
    for _, _, record in scored:
        evaluate(record, settings)
    # Legacy soft behavior only resolves touched groups.
    from .scenes import KEY
    touched = {r.quality_evidence.get(KEY, {}).get("set_id") for _, _, r in scored} - {None}
    _resolve([r for r in records if r.quality_evidence.get(KEY, {}).get("set_id") in touched], settings)
