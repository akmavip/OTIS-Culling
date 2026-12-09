"""Source-verified measurements and bounded pair audit for the V5 group policy."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from math import isfinite

from .variant_policy import PairEvidence, assess_meaningful_change, family_status, matched_subjects

VERSION = 1
PAIR_AUDIT_CAP = 8
SIFT_FALLBACK_CAP = 32


def variant_policy_enabled(settings):
    policy = settings.decision_policy or {}
    marker = policy.get("variant_policy_version")
    return (type(marker) is int and marker == VERSION
            and policy.get("params", {}).get("moment_style") in {"strict", "balanced", "compact"})


class PairAudit:
    """Retain the lowest stable peer keys with a bounded symmetric adjacency."""

    def __init__(self):
        self.by_asset = {}

    def add(self, left, right, evidence):
        if left == right:
            return
        evictions = []
        for asset, peer in ((left, right), (right, left)):
            neighbors = self.by_asset.get(asset, {})
            if peer not in neighbors and len(neighbors) >= PAIR_AUDIT_CAP:
                largest = max(neighbors)
                if peer > largest:
                    return
                evictions.append((asset, largest))
        for asset, peer in evictions:
            self.by_asset[asset].pop(peer, None)
            self.by_asset[peer].pop(asset, None)
        payload = dict(asdict(evidence), frame_order=[left, right])
        self.by_asset.setdefault(left, {})[right] = payload
        self.by_asset.setdefault(right, {})[left] = payload


@dataclass
class GeometryBudget:
    remaining: int = SIFT_FALLBACK_CAP


def _verified_gap(a, b):
    times = (a.asset.captured_at, b.asset.captured_at)
    if (all(row.asset.timestamp_confidence in {"EXIF", "PROVIDED"} for row in (a, b))
            and all(type(value) in (int,float) and isfinite(value) and value > 0 for value in times)):
        return abs(times[0] - times[1])
    return None


def _regions(left, right):
    face_a, body_a = left
    face_b, body_b = right
    regions = {"face":(face_a.get("face_region"), face_b.get("face_region")),
               "body":(body_a.get("region"), body_b.get("region"))}
    for side in ("left", "right"):
        hand_a, hand_b = body_a.get("hands", {}).get(side), body_b.get("hands", {}).get(side)
        if hand_a and hand_b:
            regions[side + "_hand"] = (hand_a.get("region"), hand_b.get("region"))
    return regions


def measure_variant_pair(a, b, settings, *, budget, should_cancel=None):
    from .burst import ZOOM_WINDOW_S
    from .geometric_match import verify_pair_geometry
    from .moments import STYLES, _preview
    from .source_detail import check_source_detail

    family = family_status(a, b)
    if family != "MATCHABLE" or a.asset.root != b.asset.root:
        return assess_meaningful_change(a, b, settings)
    pairs = matched_subjects(a, b)
    if pairs is None:
        return assess_meaningful_change(a, b, settings)

    params = (settings.decision_policy or {}).get("params", {})
    gap = _verified_gap(a, b)
    if gap is not None and gap > ZOOM_WINDOW_S:
        return PairEvidence("AMBIGUOUS", "outside_verified_window", family, "timestamp")
    left, right = _preview(a), _preview(b)
    geometry = verify_pair_geometry(left, right, {
        "keep_wide_and_close":params.get("keep_wide_and_close", False),
        "allow_sift":budget.remaining > 0,
    }, should_cancel)
    if geometry.get("method") == "SIFT":
        budget.remaining -= 1
    elif budget.remaining == 0 and geometry.get("status") != "VERIFIED":
        geometry["sift_budget_exhausted"] = True
    if geometry.get("status") == "VERIFIED":
        if pairs:
            from .source_detail import compare_region_detail
            geometry["regions"] = {}
            for identity, (one, two) in pairs.items():
                regions = _regions(one, two)
                geometry["regions"][identity] = {
                    region:compare_region_detail(a, b, dict(geometry, roi_left=boxes[0], roi_right=boxes[1]))
                    for region, boxes in regions.items() if all(boxes)
                }
        else:
            geometry["object_detail_verified"] = check_source_detail(a, b) is True
    result = assess_meaningful_change(a, b, settings, geometry=geometry)
    if gap is None or geometry.get("status") != "VERIFIED":
        return result
    burst = params.get("burst_gap_s", 3.0)
    regular_window = max(burst, STYLES[params["moment_style"]][0])
    basis = ("burst_verified_geometry" if gap <= burst else
             "verified_image_geometry" if gap <= regular_window else "verified_zoom_geometry")
    return replace(result, candidate_basis=basis)
