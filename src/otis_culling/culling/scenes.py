"""Scene discovery, complete-link confirmed sets, and reversible representatives."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import replace
from hashlib import sha256

from ..core import record_outcome
from .variants import PairFinding, compare_variants, family_digest

KEY = 'burst_v3'


def _id(prefix, values):
    return prefix + '-' + sha256('\0'.join(sorted(values)).encode()).hexdigest()[:16]


def review_group_id(record):
    return record.decision.group_id


def duplicate_group_name(record):
    rel = record.quality_evidence.get(KEY, {})
    if not rel.get("set_id"):
        return ""
    return "Nhóm " + (rel.get("group_name") or rel["set_id"])


def relation_label(record):
    rel = record.quality_evidence.get(KEY, {})
    delivery = record.quality_evidence.get("delivery_v9",{})
    if (delivery.get("reason") or delivery.get("legacy_representative_id")) and not delivery.get("suspended") and record.decision.override is None:
        from ..core import disposition
        if disposition(record)=="reject":
            return "Thu gọn cụm chụp · Đã giữ " + delivery.get("replacement_name","")
    if rel.get("compact_rejected") and record.decision.override is None:
        from ..core import disposition
        if disposition(record) == "reject":
            return "Thu gọn lượt chụp · Đã giữ " + rel.get("replacement_name","")
    state = rel.get('state')
    if state in {'CONFIRMED', 'MOMENT'}:
        if rel.get('exception') == 'NO_USABLE_REP':
            return 'Chưa có ảnh đại diện đạt yêu cầu'
        if rel.get('exception') == 'MULTIPLE_KEPT' and record.decision.override is True:
            return ('Giữ theo lựa chọn đã lưu · Nhiều đại diện' if record.decision.restored_override
                    else 'Bạn đã giữ · Nhiều đại diện')
        if rel.get('exception') == 'ALL_REJECTED':
            return 'Bỏ cả bộ theo lựa chọn tay'
        if rel.get('group_name') and rel.get('representative_id'):
            group = duplicate_group_name(record)
            if record.asset.asset_id == rel['representative_id']:
                return f"{group} · ảnh được chọn ({rel['duplicate_count'] + 1} ảnh)"
            return f"Đã giữ {rel['representative_name']} · {group}"
        if state == 'MOMENT':
            if record.asset.asset_id == rel.get('representative_id'):
                return 'Giữ · Đại diện cho khoảnh khắc'
            return f"Đã giữ {rel['representative_name']} cho khoảnh khắc này"
        if record.asset.asset_id == rel.get('representative_id'):
            return f"Giữ · Có {rel['duplicate_count']} ảnh trùng"
        if record.quality_evidence.get("policy_result"):
            from ..core import disposition
            result = {"keep": "Giữ", "reject": "Bỏ", "review": "Cần duyệt",
                      "source": "Vấn đề nguồn", "technical": "Chưa đo được"}[disposition(record)]
            return f"{result} · Trùng với {rel['representative_name']}"
        return f"Bỏ · Trùng với {rel['representative_name']}"
    if state == 'SCENE' and not record.decision.group_id:
        return ''
    if state == 'VARIANT':
        return {'left_hand':'Khác tay trái', 'right_hand':'Khác tay phải',
                'face':'Khác nét mặt', 'body':'Khác dáng thân', 'frame':'Khác bố cục'
                }.get(rel.get('region'), 'Cùng cảnh · cách chụp khác')
    return {'PROTECTED':'Nguồn ghép · được bảo vệ', 'PROVISIONAL':'Tạm gom', 'REVIEW':'Cùng cảnh · cần so',
            'VARIANT':'Biến thể riêng', 'SCENE':'Cùng cảnh'}.get(state, '')


def _labels(records):
    names = Counter(r.asset.path.name.casefold() for r in records)
    labels = {}
    for r in records:
        name = r.asset.path.name
        if names[name.casefold()] > 1:
            name = f'{r.asset.relative_path} ({r.asset.media_type} · {r.asset.root.name})'
        labels[r.asset.asset_id] = name
    collisions = Counter(n.casefold() for n in labels.values())
    return {key:(f'{name} [{key}]' if collisions[name.casefold()] > 1 else name) for key, name in labels.items()}


def refresh_display_names(records):
    if not any(KEY in r.quality_evidence for r in records):
        return
    names = _labels(records)
    for r in records:
        rel = r.quality_evidence.get(KEY)
        if rel:
            rel['display_name'] = names[r.asset.asset_id]
            rel['representative_name'] = names.get(rel.get('representative_id'), '')
            if rel.get('replacement_asset_id'):
                rel['replacement_name'] = names.get(rel['replacement_asset_id'], '')


def _restore(record):
    from .static_pair import clear_relative_blur

    clear_relative_blur(record)
    rel = record.quality_evidence.pop(KEY, {})
    if 'original_auto_keep' in rel:
        record.decision.auto_keep = rel['original_auto_keep']
    elif 'GROUP_WAS_KEPT' in record.decision.reason_codes:
        record.decision.auto_keep = True
    record.decision.group_id = None
    record.decision.machine_rank = None
    record.decision.issues.difference_update({'DUPLICATE', 'SAME_MOMENT'})
    record.decision.reason_codes = [c for c in record.decision.reason_codes if c not in
        {'GROUP_NOT_SELECTED', 'GROUP_WAS_KEPT', 'DUPLICATE_GROUP_NEEDS_REVIEW'}]
    record.quality_evidence.pop('group_rank', None)


def has_deliverable_source(record):
    return (record.status == "OK" and not record.asset.pair_conflict
            and "PAIR_CONFLICT" not in record.decision.issues
            and "METRICS_CACHE_STALE_REANALYZE" not in record.diagnostics
            and not record.quality_evidence.get("source_requires_reanalysis"))


def clean_portrait_preferences(members, settings):
    from .portrait_preference import portrait_preferences

    if (settings.workflow_version != 3 or not settings.decision_policy
            or settings.decision_policy.get("params", {}).get("representative", "quality") != "quality"
            or not all(r.decision.override is None and has_deliverable_source(r)
                       and not r.quality_evidence.get("merge_protected")
                       and r.quality_evidence[KEY].get("representative_eligible") is True for r in members)):
        return {}
    return portrait_preferences(members)


def _prefer_open_eyes(members, settings):
    from ..otis_profiles import FACTORY, less_review_v7

    policy = settings.decision_policy or {}
    if (len(members) != 2 or settings.workflow_version != 3 or not settings.eye_sensitivity
            or policy.get("id") != FACTORY or not less_review_v7(policy)
            or policy.get("params", {}).get("representative", "quality") != "quality"):
        return False
    return all(r.decision.override is None and has_deliverable_source(r)
               and not r.quality_evidence.get("merge_protected")
               and r.quality_evidence[KEY].get("representative_eligible") is True
               and not {"EYES_CLOSED", "DARK_IMAGE", "TILT_WARNING"} & r.decision.issues
               for r in members)


def resolve_set(records):
    """Choose a representative from a confirmed set with current manual locks."""
    from .burst import EDITORIAL_BASES
    ordered = sorted(records, key=lambda r: (r.decision.machine_rank or 10**9, r.asset.asset_id))
    from ..otis_profiles import policy_schema
    def modern(r):
        return bool(policy_schema(r.quality_evidence.get("policy_result", {}).get("profile", {})))
    def safe(r):
        return has_deliverable_source(r) and not (modern(r) and
            (r.quality_evidence.get("merge_protected") or
             r.quality_evidence.get("policy_result", {}).get("action") == "technical"))
    deliverable = [r for r in ordered if safe(r)]
    kept = [r for r in deliverable if r.decision.override is True]
    available = [r for r in deliverable if r.decision.override is not False
                 and r.quality_evidence[KEY].get('representative_eligible', True)
                 and (not modern(r) or r.quality_evidence.get("policy_result", {}).get("action") == "keep")]
    for r in ordered:
        r.quality_evidence[KEY].pop("representative_fallback", None)
    rep = next(iter(kept or available), None)
    if rep is None:
        from .less_review import select_best_available
        rep = select_best_available(ordered)
        if rep is not None:
            relation = rep.quality_evidence[KEY]
            relation["representative_fallback"] = {
                "version": 1, "set_id": relation["set_id"], "representative_id": rep.asset.asset_id,
            }
    clean = len(deliverable) == len(ordered) and all(
        not r.quality_evidence.get("merge_protected") and
        r.quality_evidence[KEY].get("representative_eligible",
                                    r.quality_evidence[KEY].get("original_auto_keep", False))
        for r in ordered)
    group_name = min((r.asset.path.stem for r in ordered), key=lambda name: (name.casefold(), name))
    exception = None
    if len(kept) > 1 and any(modern(r) for r in kept):
        clean = False
    if len(kept) > 1 and not clean:
        exception = 'MULTIPLE_KEPT'
    elif rep is None:
        exception = 'ALL_REJECTED' if all(r.decision.override is False for r in ordered) else 'NO_USABLE_REP'
    for r in ordered:
        rel = r.quality_evidence[KEY]
        rel.update(group_name=group_name, single_clean_pick=clean and rep is not None,
                   representative_id=rep.asset.asset_id if rep else None,
                   representative_name=rep.quality_evidence[KEY]['display_name'] if rep else '',
                   duplicate_count=len(ordered)-1, exception=exception)
        if rel.get('mixed_moment'):
            own_family = rel['family']
            other_family = rep.quality_evidence[KEY]['family'] if rep else None
            basis = rel['comparisons'].get(other_family, 'verified_source_tiles')
            if other_family == own_family and r is not rep:
                basis = 'source'
            editorial = r is rep or rep is None or basis in EDITORIAL_BASES
            rel.update(state='MOMENT' if editorial else 'CONFIRMED',
                       kind='editorial' if editorial else 'source' if basis == 'source' else 'visual_duplicate',
                       basis='verified_source_tiles' if r is rep else basis)
            r.decision.issues.difference_update({'DUPLICATE', 'SAME_MOMENT'})
            r.decision.issues.add('SAME_MOMENT' if editorial else 'DUPLICATE')
        r.decision.auto_keep = r is rep if rep else rel['original_auto_keep']
        if 'policy_result' in r.quality_evidence:
            from ..core import policy_disposition
            action, reason = policy_disposition(r.status, r.decision, r.quality_evidence)
            r.quality_evidence['policy_result'].update(final_action=action, final_reason=reason)


def resolve_manual_choices(records):
    sets = defaultdict(list)
    for record in records:
        rel = record.quality_evidence.get(KEY, {})
        if rel.get('set_id'):
            sets[rel['set_id']].append(record)
    for group in sets.values():
        resolve_set(group)
    if any(r.quality_evidence.get(KEY,{}).get("compact_shoot_id") for r in records):
        from .compact_shoot import resolve_compact_choices
        resolve_compact_choices(records)
    from .delivery_context import reconcile_delivery
    reconcile_delivery(records)
    for r in records:
        summary=r.quality_evidence.get("delivery_summary_v9")
        if summary is not None:
            from ..core import disposition
            final=sum(disposition(peer)=="keep" for peer in records)
            if final != summary["final_keep"]:
                summary.update(final_keep=final, reason="MANUAL_OR_CONTEXT_EDIT")


def stage_related_choices(records, staged):
    """Stage affected peers inside the same catalog transaction as the manual edit."""
    from .delivery_context import delivery_closure, stage_delivery_changes, KEY as DELIVERY
    staged = list(staged)
    affected=delivery_closure(records,staged)
    if any(r.asset.asset_id in affected and r.quality_evidence.get(DELIVERY) for r in records):
        from copy import deepcopy
        current={r.asset.asset_id:r for r in staged}
        for r in records:
            if r.asset.asset_id in affected and r.asset.asset_id not in current:
                current[r.asset.asset_id]=deepcopy(r)
        staged=list(current.values())
    sets = {r.quality_evidence.get(KEY, {}).get('set_id') for r in staged} - {None}
    compact = {r.quality_evidence.get(KEY, {}).get('compact_shoot_id') for r in staged} - {None}
    if not sets and not compact:
        return stage_delivery_changes(records,staged)
    if compact:
        sets.update(r.quality_evidence.get(KEY,{}).get("set_id") for r in records
                    if r.quality_evidence.get(KEY,{}).get("compact_shoot_id") in compact)
        sets.discard(None)
    changes = {r.asset.asset_id:r for r in staged}
    affected = defaultdict(list)
    for current in records:
        rel = current.quality_evidence.get(KEY, {})
        if rel.get('set_id') not in sets and rel.get("compact_shoot_id") not in compact:
            continue
        item = changes.get(current.asset.asset_id, current)
        evidence = dict(item.quality_evidence)
        if 'policy_result' in evidence:
            evidence['policy_result'] = dict(evidence['policy_result'])
        item = replace(item, decision=replace(item.decision, issues=set(item.decision.issues)),
                       quality_evidence={**evidence, KEY:dict(rel)})
        changes[item.asset.asset_id] = item
        if rel.get('set_id'):
            affected[rel['set_id']].append(item)
    for group in affected.values():
        resolve_set(group)
    if compact:
        from .compact_shoot import resolve_compact_choices
        resolve_compact_choices(list(changes.values()))
    return stage_delivery_changes(records,list(changes.values()))


def _variant_pair_finding(evidence):
    if evidence.verdict == "EXACT":
        return PairFinding("CONFIRMED", "Các tệp nguồn giống từng byte.", basis="source")
    if evidence.verdict == "REPLACEABLE":
        return PairFinding("MOMENT", "Đã đối sánh chủ thể và hành động trên ảnh nguồn.",
                           basis="verified_variant")
    if evidence.verdict == "DISTINCT":
        region = evidence.changed_regions[0]["region"] if evidence.changed_regions else "frame"
        return PairFinding("VARIANT", "Có thay đổi trên chủ thể được chứng cứ độc lập xác nhận.",
                           region, basis="action_conflict")
    if evidence.family_status == "SOURCE_CONFLICT":
        return PairFinding("REVIEW", "Ảnh chính giống nhau nhưng bộ tệp nguồn khác nhau.",
                           basis="source_conflict")
    return PairFinding("REVIEW", "Chưa đủ bằng chứng xác định hai ảnh cùng khoảnh khắc.")


def refresh_scene_variants(records, settings, *, should_cancel=None, compact=True):
    from .delivery_context import clear_delivery
    for row in records:
        if row.quality_evidence.get("delivery_v9"):
            clear_delivery(row)
    from .ranker import rank_group
    from .groups import DuplicateGroup
    from .moments import STYLES, compare_moment
    from .decision_policy import evaluate
    from .static_pair import (STATIC_BASIS, STATIC_REASON, StaticPairVerifier, clear_relative_blur,
                              manual_keep_blocks_static_merge, prioritize_static_families)
    from .variant_pair import GeometryBudget, PairAudit, measure_variant_pair, variant_policy_enabled
    from .variant_policy import PairEvidence, family_status
    style = (settings.decision_policy or {}).get('params', {}).get('moment_style', 'off')
    unified = variant_policy_enabled(settings)
    audit = PairAudit() if unified else None
    budget = GeometryBudget() if unified else None
    static_pairs = None if unified else StaticPairVerifier(settings, should_cancel)
    static_clusters = set()
    clusters = []
    comparisons = defaultdict(dict)
    reasons = {}
    witnesses = {}
    # Whole-source matches form equivalence classes, requiring one comparison
    # per distinct physical family even in a very long burst of copied files.
    families = defaultdict(list)
    for r in sorted(records, key=lambda x:x.asset.asset_id):
        clear_relative_blur(r)
        rel = r.quality_evidence[KEY]
        if rel.get("compact_shoot_id"):
            from .compact_shoot import clear_compact
            clear_compact(r)
        rel.update(state='SCENE', set_id=None, representative_id=None, representative_name='', exception=None,
                   variant_id=_id('V', [r.asset.asset_id]), reason='', region='frame', peer_id=None)
        for key in ('group_name', 'single_clean_pick', 'mixed_moment', 'family', 'comparisons', 'basis', 'kind', 'representative_eligible', 'review_conflict', 'row_pose_alternative', 'representative_fallback'):
            rel.pop(key, None)
        rel.pop("pair_evidence", None)
        rel.pop("pair_evidence_version", None)
        r.decision.issues.difference_update({'DUPLICATE', 'SAME_MOMENT'})
        r.decision.machine_rank = None
        r.decision.auto_keep = rel['original_auto_keep']
        if r.quality_evidence.get('merge_protected'):
            rel.update(state='PROTECTED', reason='Ảnh nền hoặc ảnh cho mặt được giữ riêng để ghép.')
            r.decision.auto_keep = True
            continue
        digest = family_digest(r) if not unified or family_status(r, r) == "EXACT" else None
        families[(digest if digest is not None else r.asset.asset_id)].append(r)
    ordered_families = list(families.values())
    if style in STYLES:
        ordered_families.sort(key=lambda f: (f[0].asset.captured_at, f[0].asset.asset_id))
        if static_pairs is not None:
            prioritize_static_families(ordered_families, records, settings)
    for family in ordered_families:
        a = family[0]
        if audit is not None:
            for other in family[1:]:
                audit.add(a.asset.asset_id, other.asset.asset_id,
                          PairEvidence("EXACT", "source_family_exact", "EXACT", "source"))
        placed = False
        compared = 0
        for existing in (reversed(clusters) if style in STYLES else clusters):
            # Reluctance to collapse a long ambiguous burst bounds work without
            # ever inferring A~C through B. Exact source copies bypass this cap.
            if compared + len(existing) > 96:
                reasons.setdefault(a.asset.asset_id, PairFinding('REVIEW','Loạt dài. Cần so thêm các cặp trước khi thu gọn.'))
                witnesses.setdefault(a.asset.asset_id, existing[0][0].asset.asset_id)
                break
            has_static_link = False
            for other_family in existing:
                if should_cancel and should_cancel():
                    from ..sources.fingerprints import FingerprintCancelled
                    raise FingerprintCancelled()
                b = other_family[0]
                compared += 1
                if audit is not None:
                    evidence = measure_variant_pair(a, b, settings, budget=budget, should_cancel=should_cancel)
                    audit.add(a.asset.asset_id, b.asset.asset_id, evidence)
                    finding = _variant_pair_finding(evidence)
                else:
                    finding = compare_variants(a, b)
                    if style in STYLES:
                        finding = compare_moment(a, b, style, finding)
                        from .burst import burst_moment
                        finding = burst_moment(a, b, finding, settings, should_cancel=should_cancel)
                    if finding.state not in {"CONFIRMED", "MOMENT"}:
                        verified = static_pairs.compare(a, b, finding)
                        if verified is not None:
                            finding = verified
                            has_static_link = True
                if finding.state not in {'CONFIRMED', 'MOMENT'}:
                    for left, right in ((a,b),(b,a)):
                        old = reasons.get(left.asset.asset_id)
                        if (old is None or finding.basis == 'action_conflict' or (
                                old.state == 'REVIEW' and old.basis != 'action_conflict' and finding.state == 'VARIANT')):
                            reasons[left.asset.asset_id] = finding
                            witnesses[left.asset.asset_id] = right.asset.asset_id
                    break
                for left, right in ((a,b),(b,a)):
                    comparisons[left.asset.asset_id][right.asset.asset_id] = finding.basis
            else:
                cluster_anchor = existing[0][0].asset.asset_id
                if has_static_link or cluster_anchor in static_clusters:
                    proposed = [member for group in (*existing, family) for member in group]
                    if manual_keep_blocks_static_merge(proposed):
                        continue
                    static_clusters.add(cluster_anchor)
                existing.append(family)
                placed = True
                break
        if not placed:
            clusters.append([family])

    if static_pairs is not None:
        static_pairs.publish_blur(records)

    from .portrait_rank import row_pose_alternatives
    row_peers = row_pose_alternatives(records, style, should_cancel) if style in STYLES else {}
    for r in records:
        alt = row_peers.get(r.asset.asset_id)
        if alt:
            rel = r.quality_evidence[KEY]
            rel.update(row_pose_alternative=alt, review_conflict='So người trong hàng với ảnh đã thấy rõ khuôn mặt.',
                       peer_id=alt['peer_id'], region='face')
    confirmed = []
    for cluster in clusters:
        members = [r for family in cluster for r in family]
        if len(members) == 1:
            r = members[0]
            finding = reasons.get(r.asset.asset_id)
            if r.asset.asset_id in row_peers:
                rel = r.quality_evidence[KEY]
                rel.update(state='REVIEW',reason=rel['review_conflict'])
            elif finding:
                r.quality_evidence[KEY].update(state=finding.state,reason=finding.reason,region=finding.region,
                                               peer_id=witnesses[r.asset.asset_id],person=finding.person)
                if finding.basis == 'action_conflict':
                    r.quality_evidence[KEY]['review_conflict'] = finding.reason
            continue
        ids = tuple(sorted(r.asset.asset_id for r in members))
        anchors = {family[0].asset.asset_id for family in cluster}
        links = {a:{b:v for b,v in comparisons[a].items() if b in anchors} for a in anchors}
        from .burst import EDITORIAL_BASES
        mixed_moment = any(v in EDITORIAL_BASES for others in links.values() for v in others.values())
        set_id = _id('M' if mixed_moment else 'D', ids)
        if settings.decision_policy:
            for r in members:
                evaluate(r, settings)
                policy = r.quality_evidence['policy_result']
                r.quality_evidence[KEY]['representative_eligible'] = policy['action'] == 'keep'
        variant_id = _id('V', ids)
        ranked = rank_group(members, settings, editorial=mixed_moment,
                            preferences=clean_portrait_preferences(members, settings),
                            prefer_open_eyes=mixed_moment and _prefer_open_eyes(members, settings))
        order = [row.asset_id for row in ranked]
        order.extend(sorted(set(ids)-set(order)))
        if (settings.decision_policy or {}).get("params", {}).get("representative") == "first":
            order = [r.asset.asset_id for r in sorted(members, key=lambda r: (
                r.asset.captured_at or float("inf"), r.asset.relative_path, r.asset.asset_id))]
        ranks = {key:i+1 for i,key in enumerate(order)}
        for family in cluster:
            anchor = family[0].asset.asset_id
            for r in family:
                rel = r.quality_evidence[KEY]
                own_links = links[anchor]
                source_only = len(cluster) == 1 or all(v == 'source' for v in own_links.values())
                static_link = STATIC_BASIS in own_links.values()
                rel.update(state='CONFIRMED', set_id=set_id, variant_id=variant_id,
                           reason='Đã so trực tiếp các ảnh trong cùng khoảnh khắc.' if mixed_moment else (
                               'Đã xác nhận ảnh nguồn trùng.' if source_only else
                               STATIC_REASON if static_link else 'Đã so khớp từng cặp trong bộ.'),
                           region='frame', person=None, peer_id=row_peers.get(r.asset.asset_id, {}).get('peer_id'), kind='source' if source_only else 'visual_duplicate',
                           basis='source' if source_only else STATIC_BASIS if static_link else 'landmarks')
                if mixed_moment or static_link:
                    rel.update(family=anchor, comparisons=own_links)
                if mixed_moment:
                    rel['mixed_moment'] = True
                r.decision.issues.add('DUPLICATE')
                r.decision.machine_rank = ranks[r.asset.asset_id]
        resolve_set(members)
        if settings.decision_policy:
            for r in members:
                evaluate(r, settings)
        confirmed.append(DuplicateGroup(set_id, ids, tuple(r.asset.asset_id for r in members if record_outcome(r) is True),
                                        'otis-moment-v1' if mixed_moment else 'otis-confirmed-v3', tuple(order), ranked))
    if audit is not None:
        for record in records:
            record.quality_evidence[KEY].update(
                pair_evidence_version=1, pair_evidence=audit.by_asset.get(record.asset.asset_id, {}))
    if settings.decision_policy:
        for record in records:
            if not record.quality_evidence[KEY].get('set_id'):
                evaluate(record, settings)
    if compact:
        from .compact_shoot import apply_compact_shoots
        apply_compact_shoots(records,settings,should_cancel)
    return tuple(confirmed)


def finalize_scene_members(members, settings, service, *, labels, compact=True, provisional=False):
    """Per-scene tail of apply_scenes, shared with SceneStream (v11.7).

    Writes the scene evidence for `members` and runs the per-scene phase 2.
    Membership must already be final: results are a pure function of
    (members, settings, service). Callers restore members first when needed.
    """
    # Give singletons an identity for subject/intent and AI review as well.
    scene_id = _id('S', (r.asset.asset_id for r in members))
    for r in members:
        r.decision.group_id = scene_id if len(members) > 1 else None
        r.quality_evidence[KEY] = dict(scene_id=scene_id, display_name=labels[r.asset.asset_id],
            state='PROVISIONAL' if provisional else 'SCENE', original_auto_keep=r.decision.auto_keep,
            variant_id=None, set_id=None, representative_id=None, reason='')
    if provisional:
        for r in members:
            if r.quality_evidence.get('merge_protected'):
                r.decision.auto_keep = True
        return ()
    from ..models.scene_subjects import analyze_scene_subjects
    from .merge_review import protect_complementary_sources
    analyze_scene_subjects(members, settings)
    if len(members) > 1:
        protect_complementary_sources(members)
    return tuple(refresh_scene_variants(members, settings, should_cancel=service.should_cancel, compact=compact))


def apply_scenes(records, settings, service, *, provisional=False, compact=True, streamed_scenes=None):
    from .groups import _CandidateIndex, _evidence
    from .similarity import scene_candidate
    from .v9_source import enabled, zoom_scene
    zoom_enabled = enabled(settings) and not provisional and service.verify_ambiguous is not None
    zoom_seen = set()
    # v11.7 G2-1: _restore runs after the phase-1 partition (below), so members
    # of already-streamed scenes keep their results. Phase-1 inputs (phash,
    # color, timestamps, source fingerprints) are untouched by _restore.
    photos = sorted((r for r in records if r.status == 'OK' and r.phash is not None and r.color_signature),
                    key=lambda r:r.asset.asset_id)
    labels = _labels(records)
    by_id = {r.asset.asset_id:r for r in photos}
    parents = {key:key for key in by_id}
    def find(key):
        while key != parents[key]:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key
    def join(a,b):
        left,right = find(a),find(b)
        if left != right:
            parents[max(left,right)] = min(left,right)
    evidence = {key:_evidence(r) for key,r in by_id.items()}
    index = _CandidateIndex(evidence)
    seen_families = {}
    for key,r in by_id.items():
        if settings.duplicate_sensitivity <= 0:
            break
        digest = family_digest(r)
        if digest:
            join(key,seen_families.setdefault(digest,key))
    for key,r in by_id.items():
        if settings.duplicate_sensitivity <= 0:
            break
        if service.should_cancel and service.should_cancel():
            from ..sources.fingerprints import FingerprintCancelled
            raise FingerprintCancelled()
        # Use visual neighborhoods even when two cameras have unsynchronized clocks.
        neighbors = set(index.for_asset(key))
        for band in index.bands(r.phash):
            bucket = index.all_bands[band]
            mid = bisect_left(bucket,key)
            neighbors.update(bucket[max(0,mid-8):mid+9])
        zoom_neighbors = set()
        if zoom_enabled and evidence[key].timestamp_seconds is not None:
            from .similarity import classify_pair, PairDecision
            possible = [other for other in neighbors if other != key and find(key) != find(other)
                        and evidence[other].timestamp_seconds is not None
                        and abs(evidence[key].timestamp_seconds - evidence[other].timestamp_seconds) <= 5.
                        and classify_pair(evidence[key], evidence[other], sensitivity=settings.duplicate_sensitivity)
                        is PairDecision.AMBIGUOUS]
            zoom_neighbors = set(sorted(possible, key=lambda other: (
                abs(evidence[key].timestamp_seconds - evidence[other].timestamp_seconds), other))[:6])
        def verify(other):
            if service.verify_ambiguous and service.verify_ambiguous(r, by_id[other]):
                return True
            if other not in zoom_neighbors:
                return False
            pair = tuple(sorted((key, other)))
            if pair in zoom_seen:
                return False
            zoom_seen.add(pair)
            return zoom_scene(r, by_id[other], service.should_cancel)
        for other in sorted(neighbors):
            if other == key or find(key) == find(other):
                continue
            if scene_candidate(evidence[key], evidence[other], settings.duplicate_sensitivity,
                               verify=lambda: verify(other)):
                join(key,other)
    scenes = defaultdict(list)
    for key,r in by_id.items():
        scenes[find(key)].append(r)
    for r in records:
        if r.asset.asset_id not in by_id and r.status == 'OK' and r.quality_evidence.get('merge_protected'):
            scenes[r.asset.asset_id].append(r)
    streamed = streamed_scenes if streamed_scenes is not None and not provisional else None
    streamed_ids = set().union(*(set(ids) for ids in streamed)) if streamed else set()
    for r in records:
        if r.asset.asset_id not in streamed_ids:
            _restore(r)
    confirmed = []
    for done, members in enumerate(scenes.values(), 1):
        member_ids = frozenset(r.asset.asset_id for r in members)
        if streamed is not None and member_ids in streamed:
            # Membership matches a scene finalized during streaming; keep it
            # (including its confirmed groups, so the return matches whole-run).
            confirmed.extend(streamed[member_ids])
            if service.on_progress:
                service.on_progress(done, len(scenes))
            continue
        confirmed.extend(finalize_scene_members(members, settings, service, labels=labels,
                                                compact=compact, provisional=provisional))
        if not provisional and service.on_progress:
            service.on_progress(done, len(scenes))
    return tuple(confirmed)


class SceneStream:
    """Incremental phase-1 union-find + per-scene phase-2 during scoring (v11.7 PD-05).

    Mirrors the phase-1 edge rules of apply_scenes over photos seen so far.
    A component closes once the discovery watermark passes its newest
    timestamp by 10s and no held undated photo can still join it. Closed
    scenes are finalized immediately; the final whole-run apply_scenes
    re-derives membership and re-runs any scene whose membership differs,
    so streaming can only save work, never change an outcome.
    """

    def __init__(self, settings, service):
        from .groups import _CandidateIndex
        self.settings = settings
        self.service = service
        self._index_cls = _CandidateIndex
        self.evidence = {}
        # The index shares this dict: _insert_index/_remove_from_index
        # maintain it, so for_asset() always sees records already inserted.
        self.index = _CandidateIndex(self.evidence)
        self.parents = {}
        self.members = {}
        self.by_id = {}
        self.by_digest = {}
        self.closed = {}
        self._finalized = {}
        self.dirty_roots = set()
        self.discarded = set()
        self.undated_bands = set()
        self.undated_digests = set()
        self.watermark = None
        self._zoom_seen = set()

    def _find(self, key):
        parents = self.parents
        while key != parents[key]:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    def _join(self, a, b):
        left, right = self._find(a), self._find(b)
        if left == right:
            return left
        dirty = (left in self._finalized or right in self._finalized
                 or left in self.dirty_roots or right in self.dirty_roots)
        for root in (left, right):
            member_ids = self._finalized.pop(root, None)
            if member_ids is not None:
                self.closed.pop(member_ids, None)
        root, other = (left, right) if left < right else (right, left)
        self.parents[other] = root
        self.members[root] |= self.members.pop(other)
        if dirty:
            self.dirty_roots.add(root)
        return root

    def _insert_index(self, asset_id, ev):
        self.evidence[asset_id] = ev
        item = (ev.timestamp_seconds, asset_id)
        pos = bisect_left(self.index.timed, item)
        self.index.timed.insert(pos, item)
        self.index.timestamps.insert(pos, ev.timestamp_seconds)
        for band in self._index_cls.bands(ev.phash):
            items = self.index.all_bands[band]
            items.insert(bisect_left(items, asset_id), asset_id)

    def _remove_from_index(self, asset_id):
        ev = self.evidence.pop(asset_id, None)
        if ev is None:
            return
        if ev.timestamp_seconds is not None:
            item = (ev.timestamp_seconds, asset_id)
            pos = bisect_left(self.index.timed, item)
            if pos < len(self.index.timed) and self.index.timed[pos] == item:
                del self.index.timed[pos]
                del self.index.timestamps[pos]
        for band in self._index_cls.bands(ev.phash):
            for buckets in (self.index.all_bands, self.index.undated_bands):
                items = buckets.get(band)
                if items is None:
                    continue
                pos = bisect_left(items, asset_id)
                if pos < len(items) and items[pos] == asset_id:
                    del items[pos]

    def add(self, record):
        from .groups import _evidence
        from .variants import family_digest
        asset_id = record.asset.asset_id
        if asset_id in self.by_id or asset_id in self.discarded:
            return
        if record.status != 'OK' or record.phash is None or not record.color_signature:
            return
        ev = _evidence(record)
        if ev.timestamp_seconds is None:
            # Held to the final pass: an undated photo can join any scene
            # via a phash band at any time, so it only ever blocks closure.
            for band in self._index_cls.bands(ev.phash):
                self.undated_bands.add(band)
            digest = family_digest(record)
            if digest is not None:
                self.undated_digests.add(digest)
            return
        self.by_id[asset_id] = record
        self._insert_index(asset_id, ev)
        self.parents[asset_id] = asset_id
        self.members[asset_id] = {asset_id}
        if self.watermark is None or ev.timestamp_seconds > self.watermark:
            self.watermark = ev.timestamp_seconds
        digest = family_digest(record)
        if digest:
            other = self.by_digest.get(digest)
            if other is not None:
                self._join(asset_id, other)
            else:
                self.by_digest[digest] = asset_id
        self._link_neighbors(asset_id, ev)

    def discard(self, asset_id):
        self.discarded.add(asset_id)
        if asset_id in self.by_id:
            # A provisional RAW candidate that left the manifest. Its joins
            # may have merged components; those stay dirty rather than split.
            self._remove_from_index(asset_id)
            del self.by_id[asset_id]
            if asset_id in self.parents:
                self.dirty_roots.add(self._find(asset_id))

    def _link_neighbors(self, key, ev):
        from .similarity import scene_candidate
        from .v9_source import enabled, zoom_scene
        settings = self.settings
        if settings.duplicate_sensitivity <= 0:
            return
        service = self.service
        zoom_enabled = enabled(settings) and service.verify_ambiguous is not None
        neighbors = set(self.index.for_asset(key))
        for band in self._index_cls.bands(ev.phash):
            bucket = self.index.all_bands[band]
            mid = bisect_left(bucket, key)
            neighbors.update(bucket[max(0, mid - 8):mid + 9])
        zoom_neighbors = set()
        if zoom_enabled and ev.timestamp_seconds is not None:
            from .similarity import classify_pair, PairDecision
            possible = [other for other in neighbors if other != key and self._find(key) != self._find(other)
                        and self.evidence[other].timestamp_seconds is not None
                        and abs(ev.timestamp_seconds - self.evidence[other].timestamp_seconds) <= 5.
                        and classify_pair(ev, self.evidence[other], sensitivity=settings.duplicate_sensitivity)
                        is PairDecision.AMBIGUOUS]
            zoom_neighbors = set(sorted(possible, key=lambda other: (
                abs(ev.timestamp_seconds - self.evidence[other].timestamp_seconds), other))[:6])
        def verify(other):
            if service.verify_ambiguous and service.verify_ambiguous(self.by_id[key], self.by_id[other]):
                return True
            if other not in zoom_neighbors:
                return False
            pair = tuple(sorted((key, other)))
            if pair in self._zoom_seen:
                return False
            self._zoom_seen.add(pair)
            return zoom_scene(self.by_id[key], self.by_id[other], service.should_cancel)
        for other in sorted(neighbors):
            if other == key or other not in self.parents or self._find(key) == self._find(other):
                continue
            if service.should_cancel and service.should_cancel():
                from ..sources.fingerprints import FingerprintCancelled
                raise FingerprintCancelled()
            if scene_candidate(ev, self.evidence[other], settings.duplicate_sensitivity,
                               verify=lambda: verify(other)):
                self._join(key, other)

    def _blocked_by_undated(self, ids):
        from .variants import family_digest
        member_bands = set()
        member_digests = set()
        for aid in ids:
            member_bands.update(self._index_cls.bands(self.evidence[aid].phash))
            digest = family_digest(self.by_id[aid])
            if digest is not None:
                member_digests.add(digest)
        return bool(member_bands & self.undated_bands) or bool(member_digests & self.undated_digests)

    def finalize_ready(self, all_records):
        """Finalize newly closed scenes; returns [(scene_id, member_ids)]."""
        if self.watermark is None:
            return []
        labels = None
        closed_now = []
        for root in list(self.members):
            if root in self.dirty_roots or root in self._finalized:
                continue
            ids = self.members[root]
            if self.discarded & ids:
                self.dirty_roots.add(root)
                continue
            max_time = max(self.evidence[aid].timestamp_seconds for aid in ids)
            if self.watermark <= max_time + 10.0:
                continue
            if self._blocked_by_undated(ids):
                continue
            if labels is None:
                labels = _labels(list(all_records.values()))
            members = [self.by_id[aid] for aid in sorted(ids)]
            for record in members:
                _restore(record)
            confirmed = finalize_scene_members(members, self.settings, self.service,
                                   labels=labels, compact=False, provisional=False)
            member_ids = frozenset(ids)
            scene_id = _id('S', ids)
            # Keep the confirmed groups so the final pass returns the same
            # groups tuple as a whole-run apply_scenes would.
            self.closed[member_ids] = tuple(confirmed)
            self._finalized[root] = member_ids
            closed_now.append((scene_id, tuple(sorted(ids))))
        return closed_now

    def closed_snapshot(self):
        """Streamed scenes: {frozenset(member_ids): tuple of DuplicateGroup}."""
        return dict(self.closed)

    def pending_count(self):
        return sum(len(self.members[root]) for root in self.members
                   if root not in self._finalized and root not in self.dirty_roots)
