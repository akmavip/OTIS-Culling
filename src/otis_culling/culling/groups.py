"""CM09: complete-link grouping with stable ranking and manual precedence."""
from __future__ import annotations

from dataclasses import dataclass
from bisect import bisect_left, bisect_right
from collections import defaultdict
from hashlib import sha256
from math import isfinite
from typing import Sequence

from ..core import CullingSettings, keep_quota
from ..engine import PhotoAnalysis
from .similarity import CandidateEvidence, GROUPING_VERSION, PairDecision, classify_pair


@dataclass(frozen=True)
class DuplicateGroup:
    group_id: str
    member_ids: tuple[str,...]
    machine_selected_ids: tuple[str,...]
    algorithm_version: str = GROUPING_VERSION
    ranked_member_ids: tuple[str, ...] = ()

    ranking: tuple = ()

    @property
    def ranking_status(self) -> str:
        return "RANKED" if self.machine_selected_ids else "NEEDS_REVIEW"


def _evidence(record: PhotoAnalysis) -> CandidateEvidence:
    time = record.asset.captured_at
    trusted = record.asset.timestamp_confidence in {"EXIF", "PROVIDED"}
    captured = time if trusted and isfinite(time) and time > 0 else None
    return CandidateEvidence(record.phash,captured,record.color_signature)


class _CandidateIndex:
    # Per-bucket neighborhoods keep missing-time lookup bounded even when
    # thousands of flat frames land in one bucket. Results are deterministic.
    RADIUS = 24

    def __init__(self, evidence):
        self.evidence = evidence
        self.timed = sorted((ev.timestamp_seconds, key) for key, ev in evidence.items()
                            if ev.timestamp_seconds is not None)
        self.timestamps = [stamp for stamp, _ in self.timed]
        self.all_bands = defaultdict(list)
        self.undated_bands = defaultdict(list)
        for key in sorted(evidence):
            ev = evidence[key]
            for band in self.bands(ev.phash):
                self.all_bands[band].append(key)
                if ev.timestamp_seconds is None:
                    self.undated_bands[band].append(key)

    @staticmethod
    def bands(phash):
        return ((i, phash[i:i+2]) for i in range(0, len(phash), 2))

    def for_asset(self, key):
        ev = self.evidence[key]
        candidates = set()
        if ev.timestamp_seconds is not None:
            t = ev.timestamp_seconds
            mid = bisect_left(self.timed, (t, key))
            lo = max(bisect_left(self.timestamps, t - 10), mid - 96)
            hi = min(bisect_right(self.timestamps, t + 10), mid + 97)
            candidates.update(other for _, other in self.timed[lo:hi])
        buckets = self.all_bands if ev.timestamp_seconds is None else self.undated_bands
        for band in self.bands(ev.phash):
            items = buckets.get(band, ())
            mid = bisect_left(items, key)
            candidates.update(items[max(0, mid-self.RADIUS):mid+self.RADIUS+1])
        candidates.discard(key)
        return sorted(candidates)


class DuplicateService:
    def __init__(self, verify_ambiguous=None, *, should_cancel=None, on_progress=None, identity_run=None, strategy=None):
        self.identity_run = identity_run
        self.strategy = strategy
        self.should_cancel = should_cancel
        self.on_progress = on_progress
        self.verify_ambiguous = verify_ambiguous

    def _match(self, a, b, evidence, sensitivity):
        if self.should_cancel and self.should_cancel():
            from ..sources.fingerprints import FingerprintCancelled
            raise FingerprintCancelled()
        result = classify_pair(evidence[a.asset.asset_id], evidence[b.asset.asset_id],
                               sensitivity=sensitivity)
        if result is PairDecision.AMBIGUOUS and self.verify_ambiguous is not None:
            return self.verify_ambiguous(a, b)
        return result is PairDecision.MATCH

    def build_groups(self, records: Sequence[PhotoAnalysis],
                     settings: CullingSettings) -> tuple[DuplicateGroup,...]:
        if getattr(settings, "workflow_version", 2) >= 3:
            from copy import deepcopy
            from ..otis_profiles import delivery_enabled
            if delivery_enabled(settings):
                return self.apply_groups(deepcopy(records), settings)
            from .scenes import apply_scenes
            return apply_scenes(deepcopy(records), settings, self)
        if settings.duplicate_sensitivity <= 0:
            return ()
        photos = sorted((x for x in records if x.status=="OK" and
                         x.phash is not None and x.color_signature is not None),
                        key=lambda a:a.asset.asset_id)
        evidence = {item.asset.asset_id: _evidence(item) for item in photos}
        by_id = {item.asset.asset_id: item for item in photos}
        index = _CandidateIndex(evidence)
        remaining = {item.asset.asset_id for item in photos}
        groups = []
        for photo in photos:
            if photo.asset.asset_id not in remaining:
                continue
            members=[photo]
            remaining.remove(photo.asset.asset_id)
            for candidate_id in index.for_asset(photo.asset.asset_id):
                if candidate_id not in remaining:
                    continue
                candidate = by_id[candidate_id]
                if all(self._match(candidate, existing, evidence, settings.duplicate_sensitivity)
                       for existing in members):
                    members.append(candidate)
                    remaining.remove(candidate.asset.asset_id)
            if len(members)<2:
                continue
            members.sort(key=lambda x:x.asset.asset_id)
            from .ranker import rank_group
            ranking = rank_group(members, settings)
            ranked_ids = tuple(row.asset_id for row in ranking)
            quota = keep_quota(len(members), settings)
            group_id=sha256("|".join(x.asset.asset_id for x in members).encode()).hexdigest()[:16]
            groups.append(DuplicateGroup(
                group_id,
                tuple(x.asset.asset_id for x in members),
                ranked_ids[:quota],
                ranked_member_ids=ranked_ids, ranking=ranking,
            ))
        return tuple(sorted(groups,key=lambda g:g.member_ids))

    def apply_groups(self, records: list[PhotoAnalysis],
                     settings: CullingSettings, *, provisional=False, streamed_scenes=None) -> tuple[DuplicateGroup,...]:
        if getattr(settings, "workflow_version", 2) >= 3:
            from .scenes import apply_scenes
            from .delivery_context import clear_delivery
            from .keep_budget import clear_keep_budget
            for record in records:
                clear_delivery(record)
                clear_keep_budget(record)
                record.quality_evidence.pop("delivery_summary_v9", None)
            groups = apply_scenes(records, settings, self, provisional=provisional, compact=False,
                                  streamed_scenes=streamed_scenes)
            if streamed_scenes is not None and not provisional:
                # Streamed phase 2 used provisional display names (only the
                # records seen so far); fix them from the full record set.
                from .scenes import refresh_display_names
                refresh_display_names(records)
            if settings.decision_policy:
                from .decision_policy import evaluate
                for record in records:
                    if provisional or not record.quality_evidence.get("burst_v3"):
                        evaluate(record, settings)
                if not provisional:
                    from .review_quota import apply_review_quota
                    apply_review_quota(records, settings)
                    from ..otis_profiles import delivery_enabled
                    if delivery_enabled(settings):
                        from .delivery_context import apply_delivery_contexts
                        apply_delivery_contexts(records, settings, self.identity_run, self.should_cancel,
                                                **({"strategy":self.strategy} if self.strategy is not None else {}))
                    else:
                        # V9_PHASE2: retain Phase 1 selector only for old/OFF snapshots.
                        from .compact_shoot import apply_compact_shoots
                        apply_compact_shoots(records,settings,self.should_cancel)
            if not provisional:
                from .table_coverage import apply_table_coverage
                apply_table_coverage(records, settings, self.identity_run)
                # v11.8 PD-01: keep budget runs last, on final dispositions.
                from .keep_budget import apply_keep_budget
                apply_keep_budget(records, settings, self.should_cancel, identity=self.identity_run)
            return groups
        groups=self.build_groups(records,settings)
        by_id={x.asset.asset_id:x for x in records}
        for record in records:
            decision = record.decision
            decision.issues.discard("DUPLICATE")
            decision.group_id = None
            decision.machine_rank = None
            if "GROUP_WAS_KEPT" in decision.reason_codes:
                decision.auto_keep = True
            decision.reason_codes = [code for code in decision.reason_codes if code not in
                                     {"GROUP_NOT_SELECTED", "GROUP_WAS_KEPT", "DUPLICATE_GROUP_NEEDS_REVIEW"}]
            record.quality_evidence.pop("group_rank", None)
        for group in groups:
            ranks = {asset_id: rank for rank, asset_id in enumerate(group.ranked_member_ids, 1)}
            selected = set(group.machine_selected_ids)
            evidence_by_id = {row.asset_id: row for row in group.ranking}
            for asset_id in group.member_ids:
                decision = by_id[asset_id].decision
                decision.issues.add("DUPLICATE")
                decision.group_id = group.group_id
                decision.machine_rank = ranks.get(asset_id)
                row = evidence_by_id.get(asset_id)
                if row:
                    by_id[asset_id].quality_evidence["group_rank"] = {
                        "metric": row.metric, "sharpness": row.sharpness, "closed": row.closed,
                        "close_alternative": row.close_alternative}
                if decision.machine_rank is None:
                    decision.reason_codes.append("DUPLICATE_GROUP_NEEDS_REVIEW")
                elif asset_id not in selected:
                    if decision.auto_keep:
                        decision.reason_codes.append("GROUP_WAS_KEPT")
                    decision.auto_keep = False
                    if "GROUP_NOT_SELECTED" not in decision.reason_codes:
                        decision.reason_codes.append("GROUP_NOT_SELECTED")
        return groups
