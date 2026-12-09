"""Pure data and decision contracts for the independent culling application."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from .engine import PhotoAnalysis


_REVIEW_ISSUE_GROUPS = {
    "BLUR": frozenset({"BLUR", "BLUR_SUSPECTED_GLOBAL", "MOTION_BLUR"}),
    "EYES_CLOSED": frozenset({"EYES_CLOSED", "HEAD_DOWN_EYE", "EYE_UNCERTAIN"}),
}


@dataclass
class CullingSettings:
    blur_sensitivity: int = 67
    eye_sensitivity: int = 67
    duplicate_sensitivity: int = 50
    keep_policy: str = "PERCENT"
    keep_percent: int = 30
    keep_count: int = 3
    source_mode: str = "JPG_PLUS_RAW"
    recursive_scan: bool = True
    transfer_mode: str = "COPY"
    destination_root: Path | None = None
    output_keep_template: str = "{tên gốc} da loc"
    output_reject_template: str = "{tên gốc} loi"
    intentional_tilt_deg: float = 10.0
    tilt_enabled: bool = False
    dark_warning_enabled: bool = False
    learn_preferences: bool = True
    transfer_target: str = "KEEP"
    workflow_version: int = 2
    minimum_eye_openness: float = .13
    studio_pitch_deg: float | None = None
    decision_policy: dict | None = None


@dataclass
class PhotoAsset:
    asset_id: str
    path: Path
    root: Path
    relative_path: str
    width: int = 0
    height: int = 0
    captured_at: float = 0.0
    is_readable: bool = True
    media_type: str = "JPG"    # JPG, RAW, or OTHER
    companions: tuple[Path, ...] = ()  # RAW/JPG/XMP with the same root-relative stem
    source_dimensions_known: bool = False  # Upright source pixels, before analysis resizing.
    timestamp_confidence: str = "PROVIDED"  # Explicit timestamps supplied by API callers.
    pair_conflict: bool = False
    capture_clock: dict | None = None


@dataclass
class PhotoDecision:
    asset_id: str
    issues: set[str] = field(default_factory=set)
    auto_keep: bool = True
    override: Optional[bool] = None
    reason_codes: list[str] = field(default_factory=list)
    machine_rank: Optional[int] = None
    group_id: Optional[str] = None
    revision: int = 0
    restored_override: bool = field(default=False, compare=False)  # Presentation provenance only.

    @property
    def is_kept(self) -> bool:
        return self.auto_keep if self.override is None else self.override

    def set_manual(self, value: bool, *, restored: bool = False) -> None:
        self.override = bool(value)
        self.restored_override = restored
        self.revision += 1

    def matches_review_issue(self, category: str) -> bool:
        """Match a results chip against the photo's original evidence codes."""
        codes = _REVIEW_ISSUE_GROUPS.get(category)
        if codes is not None:
            return not self.issues.isdisjoint(codes)
        return category == "ANY" or category in self.issues


# These are classified warnings on a photo. An unavailable model or an unknown
# eye status on its own supplies no positive evidence for this queue.
_REVIEW_WARNINGS = frozenset({
    "EYE_UNCERTAIN", "HEAD_DOWN_EYE", "AWAY_FROM_CAMERA", "FACE_REGION_UNCERTAIN",
    "FACE_NOT_VISIBLE", "POSSIBLE_OUTSIDER", "BLUR_SUSPECTED_GLOBAL", "DARK_IMAGE",
    "TILT_WARNING", "BLUR", "EYES_CLOSED", "FACE_CHECK_UNAVAILABLE", "EDGE_INTRUDER",
    "MOTION_BLUR", "TURNED_AWAY",
})


_FACE_FAILURES = frozenset({
    "FACE_MODEL_ERROR", "MODEL_PROVIDER_UNAVAILABLE", "MODEL_UNAVAILABLE",
    "MODEL_MANIFEST_MISSING", "MODEL_MANIFEST_INVALID", "MODEL_LICENSE_UNVERIFIED",
    "MODEL_LICENSE_EVIDENCE_MISSING", "MODEL_HASH_MISMATCH",
})


def _v3_evidence(version, quality):
    if version is not None:
        return version >= 3
    return "burst_v3" in quality or "variant_observation" in quality


def _legacy_face_exception(evidence):
    # LocalFaceAnalyzer used to put its caught exception class and message only
    # in the provider's own diagnostics on an UNKNOWN/UNAVAILABLE empty result.
    if evidence.get("eye_status") not in {"UNKNOWN", "UNAVAILABLE"} or evidence.get("face_count") != 0:
        return False
    for message in evidence.get("diagnostics", ()):
        if isinstance(message, str):
            kind, separator, _ = message.partition(":")
            if separator and kind.isidentifier() and (kind.endswith(("Error", "Exception")) or kind == "error"):
                return True
    return False


def update_face_check_issue(decision, diagnostics, quality, version, enabled, face_evidence):
    """Reflect an explicit failure of a requested check, including in older snapshots."""
    failed = enabled and _v3_evidence(version, quality) and (
        any(isinstance(message, str) and (message.partition(":")[0] in _FACE_FAILURES
                                          or message.startswith("MODEL_WORKER_"))
            for message in diagnostics) or _legacy_face_exception(face_evidence)
    )
    if failed:
        decision.issues.add("FACE_CHECK_UNAVAILABLE")
    else:
        decision.issues.discard("FACE_CHECK_UNAVAILABLE")


def _clean_spare(decision, quality):
    rel = quality.get("burst_v3", {})
    return (rel.get("single_clean_pick") and rel.get("representative_id")
            and decision.asset_id != rel["representative_id"])


def visible_override(record):
    from .otis_profiles import policy_schema
    if policy_schema(record.quality_evidence.get("policy_result", {}).get("profile")):
        return record.decision.override
    if record.decision.override is True and _clean_spare(record.decision, record.quality_evidence):
        return None
    return record.decision.override


def valid_delivery_proof_v3(asset_id, delivery, base_reason):
    """R3 proof shape only; dependency signatures are rechecked on reconciliation."""
    if not isinstance(delivery, dict) or type(delivery.get("version")) is not int or delivery["version"] != 2:
        return False
    if type(delivery.get("selector_version")) is not int or delivery["selector_version"] != 3:
        return False
    if delivery.get("reason") != "SHOOT_CONTEXT_REDUNDANT" or not all(
            isinstance(delivery.get(k), str) and delivery[k]
            for k in ("context_id", "background_id", "content_unit_id")):
        return False
    target = delivery.get("replacement_asset_id")
    proof = delivery.get("proof")
    if not isinstance(target, str) or not target or target == asset_id or not isinstance(proof, dict):
        return False
    if (type(proof.get("version")) is not int or proof["version"] != 2
            or proof.get("background") != "SAME_BACKGROUND"
            or proof.get("content") != "ALTERNATIVE" or proof.get("replacement") != "SAFE"
            or proof.get("content_basis") not in ("LOCALIZED_EDITORIAL", "V1_SUPPORTED")):
        return False
    if (proof.get("subject"), proof.get("count_state"), proof.get("physical_route")) not in (
            ("COMPLETE_OBSERVED", "OBSERVED", "UNKNOWN"), ("COMPLETE_VERIFIED", "VERIFIED", "LIVE")):
        return False
    witnesses, sigs, spares = (proof.get(k) for k in ("witness_ids", "signatures", "spare_ids"))
    if (not isinstance(witnesses, (list, tuple)) or not 2 <= len(witnesses) <= 128
            or not all(isinstance(w, str) and w for w in witnesses)
            or len(set(witnesses)) != len(witnesses) or not isinstance(sigs, dict)
            or set(witnesses) != set(sigs) or not {asset_id, target} <= set(witnesses)
            or not all(isinstance(v, str) and len(v) == 64
                       and all(c in "0123456789abcdef" for c in v) for v in sigs.values())
            or not isinstance(spares, (list, tuple)) or len(spares) > len(witnesses) - 2
            or not all(isinstance(s, str) for s in spares)
            or len(set(spares)) != len(spares) or not set(spares) <= set(witnesses) - {asset_id, target}):
        return False
    if delivery.get("evidence_signature")!=sigs[asset_id]:
        return False
    fallback = proof.get("fallback_verified")
    return (type(fallback) is bool and fallback == (base_reason == "LESS_REVIEW_BEST_AVAILABLE")
            and (not fallback or bool(spares)))


def _r3_delivery_profile(profile):
    return (isinstance(profile,dict) and type(profile.get("delivery_selector_version")) is int
            and profile["delivery_selector_version"] == 3
            and profile.get("id") == "otis" and profile.get("mode") == "less_review"
            and profile.get("policy_version") == 1 and type(profile.get("version")) is int
            and profile["version"] >= 1 and profile.get("variant_policy_version") == 0
            and profile.get("less_review_policy_version") == 1
            and profile.get("delivery_context_version") == 1
            and isinstance(profile.get("delivery_options"), dict)
            and profile["delivery_options"].get("enabled") is True
            and isinstance(profile.get("shoot_options"), dict)
            and profile["shoot_options"].get("enabled") is True)


def _v10_delivery_profile(profile):
    return (isinstance(profile,dict) and type(profile.get("delivery_selector_version")) is int
            and profile["delivery_selector_version"]==4
            and _r3_delivery_profile(dict(profile,delivery_selector_version=3)))


def valid_delivery_proof_v4(asset_id,delivery,base_reason):
    """Versioned positive direct proof shape; signatures checked by reconciliation."""
    if not isinstance(delivery,dict) or type(delivery.get("version")) is not int or delivery["version"]!=3:
        return False
    if type(delivery.get("selector_version")) is not int or delivery["selector_version"]!=4:
        return False
    if delivery.get("reason")!="SHOOT_CONTEXT_REDUNDANT" or not all(
            isinstance(delivery.get(k),str) and delivery[k] for k in ("context_id","background_id","content_unit_id")):
        return False
    target=delivery.get("replacement_asset_id");p=delivery.get("proof")
    if not isinstance(target,str) or not target or target==asset_id or not isinstance(p,dict):
        return False
    if (type(p.get("version")) is not int or p["version"]!=3 or p.get("replacement")!="SAFE"
            or p.get("fallback_verified") is not False or base_reason=="LESS_REVIEW_BEST_AVAILABLE"):
        return False
    w,sigs,spares,pairs=(p.get(k) for k in ("witness_ids","signatures","spare_ids","direct_pairs"))
    if (not isinstance(w,(list,tuple)) or not 2<=len(w)<=128 or not all(isinstance(x,str) and x for x in w)
            or len(set(w))!=len(w) or not isinstance(sigs,dict) or set(w)!=set(sigs)
            or not all(isinstance(v,str) and len(v)==64 and all(c in "0123456789abcdef" for c in v) for v in sigs.values())
            or not isinstance(spares,(list,tuple)) or not all(isinstance(x,str) and x for x in spares)
            or len(set(spares))!=len(spares) or {asset_id,target}&set(spares)
            or set(w)!={asset_id,target,*spares} or delivery.get("evidence_signature")!=sigs.get(asset_id)
            or not isinstance(pairs,(list,tuple)) or len(pairs)!=len(spares)+1):
        return False
    sources=set()
    for pair in pairs:
        if not isinstance(pair,dict) or not isinstance(pair.get("source_id"),str):
            return False
        if (pair.get("target_id")!=target or pair.get("background")!="SAME_BACKGROUND"
                or pair.get("content")!="ALTERNATIVE" or pair.get("physical_route")!="UNKNOWN"
                or (pair.get("subject"),pair.get("count_state"),pair.get("content_basis")) not in
                (("COMPLETE_OBSERVED","OBSERVED","V10_OBSERVED"),("STATIC_OBSERVED","OBSERVED_STATIC","V10_STATIC"))):
            return False
        sources.add(pair["source_id"])
    return sources=={asset_id,*spares}


# v11.19 T2: defects that Ít duyệt rejects by itself; aligned Thận trọng sends them to Duyệt.
CAUTIOUS_DEFECTS = frozenset({"EYES_CLOSED", "BLUR", "MOTION_BLUR", "DARK_IMAGE", "EDGE_INTRUDER",
                              "POSSIBLE_OUTSIDER"})
CAUTIOUS_POSE_REVIEW = "CAUTIOUS_POSE_REVIEW"


def policy_disposition(status, decision, quality):
    action, reason = _policy_disposition_budgeted(status, decision, quality)
    if (action == "reject" and decision.override is None and not quality.get("merge_protected")
            and quality.get("policy_result", {}).get("profile", {}).get("cautious_review_version") == 1):
        if reason in CAUTIOUS_DEFECTS:
            return "review", reason
        if reason == "KEEP_BUDGET_RESERVE" and (quality.get("keep_budget_v6") or {}).get("cause") == "POSE":
            return "review", CAUTIOUS_POSE_REVIEW
    return action, reason


def _policy_disposition_budgeted(status, decision, quality):
    action, reason = _policy_disposition_base(status, decision, quality)
    action, reason = _table_coverage_disposition(action, reason, decision, quality)
    # v11.8 keep budget: a recorded surplus keep becomes "Dự phòng". Manual and
    # merge protection win inside is_reserve; snapshots without a marker are unchanged.
    if (action == "keep" and ("keep_budget_v1" in quality or "keep_budget_v2" in quality
                              or "keep_budget_v3" in quality or "keep_budget_v5" in quality
                              or "keep_budget_v6" in quality)
            and quality.get("policy_result", {}).get("profile", {}).get("delivery_selector_version") == 4):
        from .culling.keep_budget import REASON, is_reserve
        if is_reserve(decision, quality):
            return "reject", REASON
    return action, reason


def _table_coverage_disposition(action, reason, decision, quality):
    """Apply a recorded v11.5/v11.6 coverage marker (rescue-only).

    The marker is written by culling.table_coverage.apply_table_coverage;
    the evidence behind it was verified there. Without a marker this
    returns the base disposition unchanged. Manual overrides always win.
    """
    if action != "reject" or decision.override is not None:
        return action, reason
    profile = quality.get("policy_result", {}).get("profile", {})
    from .culling.table_toast import enabled_for_profile

    if not enabled_for_profile(profile):
        return action, reason
    marker = quality.get("table_coverage")
    if isinstance(marker, dict) and marker.get("version") == 1:
        role = marker.get("role")
        if role == "rescued" and reason in {"EYES_CLOSED", "BLUR", "EDGE_INTRUDER"}:
            return "review", "TABLE_COVERAGE_REVIEW"
        if role == "guest_edge" and reason == "EDGE_INTRUDER":
            others = [rule for rule in quality.get("policy_result", {}).get("rules", ())
                      if rule.get("applies") and rule.get("sufficient") and rule.get("enabled")
                      and rule.get("action") == "reject" and rule.get("code") != "EDGE_INTRUDER"]
            if not others:
                return "keep", "TABLE_COVERAGE_GUEST_EDGE"
    group = quality.get("group_edge_review")
    if isinstance(group, dict) and group.get("version") == 1 and group.get("role") == "review":
        if reason == "EDGE_INTRUDER":
            others = [rule for rule in quality.get("policy_result", {}).get("rules", ())
                      if rule.get("applies") and rule.get("sufficient") and rule.get("enabled")
                      and rule.get("action") == "reject" and rule.get("code") != "EDGE_INTRUDER"]
            if not others:
                return "review", "GROUP_EDGE_REVIEW"
    return action, reason

def _policy_disposition_base(status, decision, quality):
    action, reason = _policy_disposition_without_delivery(status, decision, quality)
    delivery = quality.get("delivery_v9", {})
    profile = quality.get("policy_result", {}).get("profile", {})
    if profile.get("delivery_selector_version") == 4:
        if (action=="keep" and decision.override is None and not quality.get("merge_protected")
                and _v10_delivery_profile(profile) and valid_delivery_proof_v4(decision.asset_id,delivery,reason)
                and delivery.get("suspended") is False):
            return "reject","SHOOT_CONTEXT_REDUNDANT"
        if "table_toast" in quality and not _clean_spare(decision, quality):
            from .culling.table_toast import enabled_for_profile, table_toast_disposition

            if enabled_for_profile(profile):
                return table_toast_disposition(action, reason, decision, quality)
        return action,reason
    if profile.get("delivery_selector_version") == 3:
        if (action == "keep" and decision.override is None and not quality.get("merge_protected")
                and _r3_delivery_profile(profile)
                and valid_delivery_proof_v3(decision.asset_id, delivery, reason)
                and delivery.get("suspended") is False):
            return "reject", "SHOOT_CONTEXT_REDUNDANT"
        return action, reason
    if profile.get("delivery_selector_version") == 2:
        proof = delivery.get("proof", {})
        if not isinstance(proof, dict):
            return action, reason
        witnesses = proof.get("witness_ids", ())
        signatures = proof.get("signatures", {})
        target = delivery.get("replacement_asset_id")
        if (action == "keep" and decision.override is None and not quality.get("merge_protected")
                and type(profile.get("delivery_selector_version")) is int
                and profile.get("id") == "otis" and profile.get("mode") == "less_review"
                and profile.get("policy_version") == 1 and profile.get("version", 0) >= 1
                and profile.get("variant_policy_version") == 0
                and profile.get("less_review_policy_version") == 1
                and profile.get("delivery_context_version") == 1
                and profile.get("delivery_options", {}).get("enabled") is True
                and profile.get("shoot_options", {}).get("enabled") is True
                and delivery.get("version") == 1 and delivery.get("selector_version") == 2
                and delivery.get("context_id") and delivery.get("content_unit_id")
                and delivery.get("reason") == "SHOOT_CONTEXT_REDUNDANT"
                and delivery.get("suspended") is False
                and isinstance(target, str) and target and target != decision.asset_id
                and proof.get("version") == 1 and proof.get("roster") == "DIRECT"
                and proof.get("background") == "DIRECT" and proof.get("content") == "SAME_SETUP_ALTERNATIVE"
                and proof.get("replacement") == "SAFE"
                and isinstance(witnesses, (list, tuple)) and 2 <= len(witnesses) <= 128
                and isinstance(signatures, dict) and all(isinstance(w, str) for w in witnesses)
                and set(witnesses) == set(signatures) and {decision.asset_id, target} <= set(witnesses)
                and (reason != "LESS_REVIEW_BEST_AVAILABLE" or proof.get("fallback_verified") is True)):
            return "reject", "SHOOT_CONTEXT_REDUNDANT"
        return action, reason
    if (action == "keep" and reason != "LESS_REVIEW_BEST_AVAILABLE"
            and "delivery_selector_version" not in profile and "selector_version" not in delivery
            and decision.override is None and not quality.get("merge_protected")
            and profile.get("id") == "otis" and profile.get("mode") == "less_review"
            and profile.get("delivery_context_version") == 1
            and profile.get("delivery_options", {}).get("enabled") is True
            and delivery.get("version") == 1 and delivery.get("context_id")
            and not delivery.get("suspended")
            and delivery.get("reason") in {"SMALL_POSE_VARIANT", "CONTEXT_CAP", "DELIVERY_BUDGET"}
            and delivery.get("replacement_asset_id") and delivery["replacement_asset_id"] != decision.asset_id):
        return "reject", delivery["reason"]
    return action, reason


def _policy_disposition_without_delivery(status, decision, quality):
    result = quality["policy_result"]
    relation = quality.get("burst_v3", {})
    fallback = relation.get("representative_fallback")
    if status != "OK":
        return "technical", status
    if quality.get("source_requires_reanalysis"):
        return "technical", "STALE_SOURCE"
    if "PAIR_CONFLICT" in decision.issues:
        return "source", "PAIR_CONFLICT"
    modern = result.get("profile", {}).get("policy_version") == 1 and result.get("profile", {}).get("version", 0) >= 1
    if modern:
        if result["action"] == "technical":
            return result["action"], result["winning"]
        if decision.override is not None:
            return ("keep" if decision.override else "reject"), "MANUAL"
        if quality.get("merge_protected"):
            return "review", "MERGE_SOURCE"
        if (result.get("profile", {}).get("v9_recipe_version") == 1
                and not result.get("profile", {}).get("delivery_options", {}).get("enabled")  # V9_PHASE2: legacy cap only when OFF
                and result["action"] == "keep" and relation.get("compact_rejected") is True
                and relation.get("replacement_asset_id") and relation["replacement_asset_id"] != decision.asset_id):
            return "reject", "COMPACT_SHOOT"
        if fallback:
            from .culling.less_review import fallback_keep_allowed
            if fallback_keep_allowed(status, decision, quality):
                return "keep", "LESS_REVIEW_BEST_AVAILABLE"
        if result["action"] == "reject":
            return result["action"], result["winning"]
    if decision.override is not False and _clean_spare(decision, quality):
        reason = "SAME_MOMENT" if quality["burst_v3"]["state"] == "MOMENT" else "CONFIRMED_DUPLICATE"
        return "reject", reason
    if decision.override is not None:
        return ("keep" if decision.override else "reject"), "MANUAL"
    if quality.get("merge_protected"):
        return "review", "MERGE_SOURCE"
    if fallback and relation.get("representative_id") == decision.asset_id:
        return result["action"], result["winning"]
    if relation.get("exception") == "NO_USABLE_REP":
        return result["action"], result["winning"]
    if relation.get("state") == "MOMENT":
        if decision.auto_keep and relation.get("representative_id"):
            return "keep", "REPRESENTATIVE_MOMENT"
        if relation.get("representative_id"):
            # A real technical defect remains visible even if the studio keeps spare frames.
            if result["action"] in {"technical", "reject"}:
                return result["action"], result["winning"]
            return result.get("moment_action", "keep"), "SAME_MOMENT"
        return result["action"], result["winning"]
    if relation.get("state") == "CONFIRMED":
        return ("keep" if decision.auto_keep else result.get("duplicate_action", "reject")), "CONFIRMED_DUPLICATE"
    return result["action"], result["winning"]


def disposition(record):
    if record.quality_evidence.get("policy_result"):
        return policy_disposition(record.status, record.decision, record.quality_evidence)[0]
    outcome = record_outcome(record)
    return ("keep" if outcome else "reject") if outcome is not None else (
        "review" if record.status == "OK" else "technical")


def review_outcome(status: str, decision: PhotoDecision, quality_evidence: dict | None = None,
                   workflow_version: int | None = None) -> bool | None:
    """Resolve the delivery decision. None covers review and unfinished analysis."""
    if (quality_evidence or {}).get("policy_result") and workflow_version in (None, 3):
        action, _ = policy_disposition(status, decision, quality_evidence)
        return {"keep": True, "reject": False}.get(action)
    if status == "UNREADABLE":
        return False
    if status != "OK":
        return None
    if _clean_spare(decision, quality_evidence or {}):
        return False
    if decision.override is not None:
        return decision.override
    if "PAIR_CONFLICT" in decision.issues:
        return None
    quality = quality_evidence or {}
    relation = quality.get("burst_v3") or {}
    # Older v3 snapshots already identify their pipeline by its measurements.
    if not _v3_evidence(workflow_version, quality) or not decision.auto_keep:
        return decision.auto_keep
    if relation.get("state") == "CONFIRMED" or quality.get("merge_protected"):
        return decision.auto_keep
    if relation.get("state") == "REVIEW" or not decision.issues.isdisjoint(_REVIEW_WARNINGS):
        return None
    return decision.auto_keep


def record_outcome(record: PhotoAnalysis) -> bool | None:
    return review_outcome(record.status, record.decision, record.quality_evidence, record.workflow_version)


def needs_review(record: PhotoAnalysis) -> bool:
    """An analyzed photo awaiting an explicit keep/reject choice."""
    return disposition(record) == "review"


def keep_quota(group_size: int, settings: CullingSettings) -> int:
    """Default source-mode group policy is PERCENT 30%, count-mode backup is 3."""
    n = int(group_size)
    if n <= 0:
        return 0
    if settings.keep_policy.upper() == "COUNT":
        return max(1, min(n, int(settings.keep_count)))
    percent = max(1, min(100, int(settings.keep_percent)))
    return max(1, min(n, (n * percent + 99) // 100))
