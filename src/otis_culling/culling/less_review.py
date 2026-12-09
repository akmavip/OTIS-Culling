"""Choose a guarded representative when a confirmed set has no usable keep."""
from ..otis_profiles import less_review_v7

RELATION_CODES = {"CONFIRMED_DUPLICATE", "SAME_MOMENT"}
HARD_DEFECTS = {"BLUR", "MOTION_BLUR", "DARK_IMAGE", "EDGE_INTRUDER"}


def _eligible(status, decision, quality):
    result = quality.get("policy_result", {})
    if (status != "OK" or decision.override is not None or "PAIR_CONFLICT" in decision.issues
            or quality.get("source_requires_reanalysis") or quality.get("merge_protected")
            or not less_review_v7(result.get("profile"))
            or result.get("action") != "reject" or result.get("raw_winning") != "EYES_CLOSED"
            or "EYES_CLOSED" not in decision.issues
            or "SHARP_SUBJECT" not in result.get("positive_signs", ())
            or {"STALE_MEASUREMENTS", "FACE_MEASUREMENTS"} & set(result.get("needs_reanalysis", ()))):
        return False
    applicable = [r for r in result.get("rules", ()) if r.get("applies")]
    # The safety criteria for a fallback apply even when a hard-defect rule is off.
    if any(r["code"] in HARD_DEFECTS and r["sufficient"] for r in applicable):
        return False
    active = [r for r in applicable if r.get("enabled")]
    return (any(r["code"] == "EYES_CLOSED" and r["action"] == "reject" and r["sufficient"] for r in active)
            and not any(r["action"] in {"review", "technical"}
                        or (r["action"] == "reject" and r["code"] not in RELATION_CODES | {"EYES_CLOSED"})
                        for r in active))


def fallback_keep_allowed(status, decision, quality):
    relation = quality.get("burst_v3", {})
    marker = relation.get("representative_fallback", {})
    return (marker.get("version") == 1 and bool(relation.get("set_id"))
            and marker.get("set_id") == relation["set_id"]
            and marker.get("representative_id") == relation.get("representative_id") == decision.asset_id
            and relation.get("state") in {"MOMENT", "CONFIRMED"} and decision.auto_keep
            and _eligible(status, decision, quality))


def select_best_available(records):
    from .portrait_preference import _subjects, portrait_preferences
    from .scenes import KEY, has_deliverable_source

    if len(records) < 2:
        return None
    set_id = records[0].quality_evidence[KEY].get("set_id")
    profiles = [r.quality_evidence.get("policy_result", {}).get("profile", {}) for r in records]
    if not set_id or not all(
        r.workflow_version == 3 and less_review_v7(profile)
        and r.quality_evidence[KEY].get("set_id") == set_id
        and r.quality_evidence[KEY].get("state") in {"MOMENT", "CONFIRMED"}
        for r, profile in zip(records, profiles)
    ):
        return None
    strategy = profiles[0].get("representative_strategy")
    if strategy not in {"first", "quality"} or any(p.get("representative_strategy") != strategy for p in profiles):
        return None
    candidates = [r for r in records if has_deliverable_source(r)
                  and _eligible(r.status, r.decision, r.quality_evidence)
                  and _subjects(r, allow_closed=True)]
    if not candidates:
        return None

    def rank(record):
        return record.decision.machine_rank or 10**9, record.asset.asset_id

    if strategy == "first":
        return min(candidates, key=rank)
    preferences = portrait_preferences(candidates, allow_closed=True)
    if preferences:
        return min(candidates, key=lambda r: (preferences[r.asset.asset_id], rank(r)))
