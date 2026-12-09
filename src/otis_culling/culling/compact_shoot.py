"""Conservative, opt-in delivery selection across verified shoot episodes.

The legacy set relation is immutable here; a separate relation controls delivery.
"""
from collections import defaultdict

from ..core import disposition, policy_disposition
from ..analysis import hamming_distance256
from ..otis_profiles import compact_cap
from .scenes import KEY, _id, has_deliverable_source
from .v9_source import enabled, episode_pair, cancelled

NEIGHBORS = 8
FIELDS = ("compact_shoot_id", "compact_anchors", "compact_rank", "compact_shoot_cap", "compact_rejected",
          "replacement_asset_id", "replacement_name", "compact_reason")


def clear_compact(record):
    rel = record.quality_evidence.get(KEY, {})
    for key in FIELDS:
        rel.pop(key, None)


def _unit(record):
    return record.quality_evidence[KEY].get("set_id") or record.asset.asset_id


def _safe(record):
    return (has_deliverable_source(record) and not record.asset.companions
            and record.asset.media_type != "RAW" and not record.quality_evidence.get("merge_protected")
            and not record.quality_evidence.get("edge_regions")
            and not {"EDGE_INTRUDER", "FACE_REGION_UNCERTAIN", "FACE_NOT_VISIBLE",
                     "METRICS_CACHE_STALE_REANALYZE"} & record.decision.issues
            and not record.quality_evidence.get(KEY, {}).get("review_conflict")
            and record.quality_evidence.get("policy_result", {}).get("action") == "keep"
            and record.quality_evidence.get("policy_result", {}).get("profile", {}).get("v9_recipe_version") == 1)


def _rank(anchors, settings):
    from .ranker import rank_group
    by_id = {r.asset.asset_id:r for r in anchors}
    ranked = list(rank_group(anchors, settings, editorial=True))
    order = [x.asset_id for x in ranked]
    if len(ranked) > 2:
        first = ranked[0]
        comparable = [x for x in ranked[1:] if x.metric == first.metric
                      and x.closed <= first.closed and x.sharpness >= .85 * first.sharpness]
        if comparable:
            winner = max(comparable, key=lambda x: (
                hamming_distance256(by_id[first.asset_id].phash, by_id[x.asset_id].phash),
                -order.index(x.asset_id)))
            order.remove(winner.asset_id)
            order.insert(1,winner.asset_id)
    order.extend(sorted(set(by_id)-set(order)))
    return order


def _sync(record):
    result = record.quality_evidence.get("policy_result")
    if result:
        action,reason = policy_disposition(record.status,record.decision,record.quality_evidence)
        result.update(final_action=action,final_reason=reason)


def resolve_compact_choices(records):
    """Recompute cap after a manual edit, without re-reading images or changing sets.

    If an unverified spare becomes the representative, abstain rather than infer
    transitive proof through its old representative. Manual keeps exceed the cap.
    """
    groups = defaultdict(list)
    for r in records:
        rel = r.quality_evidence.get(KEY,{})
        if rel.get("compact_shoot_id"):
            groups[rel["compact_shoot_id"]].append(r)
            for field in ("compact_rejected","replacement_asset_id","replacement_name","compact_reason"):
                rel.pop(field,None)
    for members in groups.values():
        by_id = {r.asset.asset_id:r for r in members}
        anchor_ids = tuple(members[0].quality_evidence[KEY].get("compact_anchors",()))
        # Use the stored episode cap, never today's selected Gu, for history
        # and manual transactions. Legacy V9 has no field and means two.
        try:
            caps = {compact_cap(r.quality_evidence[KEY]) for r in members}
        except ValueError:
            caps = set()
        if len(caps) != 1:
            for r in members:
                _sync(r)
            continue
        cap = caps.pop()
        available = [r for r in members if disposition(r)=="keep"]
        if not anchor_ids or any(i not in by_id for i in anchor_ids) or any(
                r.asset.asset_id not in anchor_ids or not _safe(r) for r in available):
            for r in members:
                _sync(r)
            continue
        ordered = sorted(available,key=lambda r:(r.quality_evidence[KEY]["compact_rank"],r.asset.asset_id))
        manual = [r for r in ordered if r.decision.override is True]
        chosen = manual + [r for r in ordered if r.decision.override is None][:max(0,cap-len(manual))]
        selected = {r.asset.asset_id for r in chosen}
        dropped = {r.asset.asset_id for r in ordered if r.asset.asset_id not in selected}
        if chosen:
            target = chosen[0]
            for r in members:
                rel = r.quality_evidence[KEY]
                action,reason = policy_disposition(r.status,r.decision,r.quality_evidence)
                # A spare whose original representative was compacted must
                # still point to a deliverable photo, without rewriting set_id.
                if (r.decision.override is None and _safe(r) and
                        (r.asset.asset_id in dropped or
                         (action=="reject" and reason in {"SAME_MOMENT","CONFIRMED_DUPLICATE"}
                          and rel.get("representative_id") in dropped))):
                    rel.update(compact_rejected=True,replacement_asset_id=target.asset.asset_id,
                               replacement_name=target.quality_evidence[KEY].get("display_name",target.asset.path.name),
                               compact_reason=f"Thu gọn cùng lượt chụp: giữ tối đa {cap} ảnh đã xác minh.")
        for r in members:
            _sync(r)


def apply_compact_shoots(records,settings,should_cancel=None):
    from ..otis_profiles import delivery_enabled
    if delivery_enabled(settings):
        return  # V9_PHASE2: new selector exclusively owns final delivery.
    for r in records:
        if r.quality_evidence.get(KEY, {}).get("compact_shoot_id"):
            clear_compact(r)
            _sync(r)
    if not enabled(settings) or not settings.duplicate_sensitivity or settings.decision_policy["params"].get("moment_style")=="off":
        return
    cap = compact_cap(settings.decision_policy)
    scenes = defaultdict(list)
    for r in records:
        rel = r.quality_evidence.get(KEY,{})
        if rel.get("scene_id"):
            scenes[rel["scene_id"]].append(r)
    for scene in scenes.values():
        cancelled(should_cancel)
        units = defaultdict(list)
        for r in scene:
            units[_unit(r)].append(r)
        # One currently deliverable anchor per set; a non-single selection or
        # unresolved member is not evidence of a replaceable set.
        anchors = []
        for unit in units.values():
            keeps = [r for r in unit if disposition(r)=="keep"]
            if len(keeps)==1 and _safe(keeps[0]) and all(
                    has_deliverable_source(r) and not r.quality_evidence.get("merge_protected")
                    and not r.asset.companions and r.asset.media_type!="RAW" for r in unit):
                anchors.append(keeps[0])
        anchors.sort(key=lambda r:(r.asset.captured_at or 0,r.asset.asset_id))
        by_id = {r.asset.asset_id:r for r in anchors}
        graph = defaultdict(set)
        for i,a in enumerate(anchors):
            for b in anchors[i+1:i+1+NEIGHBORS]:
                if not a.asset.captured_at or not b.asset.captured_at or b.asset.captured_at-a.asset.captured_at>8.:
                    break
                cancelled(should_cancel)
                # One canonical fit includes bilateral source/ROI proof.
                # No transitive links may create a delivery rejection.
                if episode_pair(a,b,settings,should_cancel):
                    graph[a.asset.asset_id].add(b.asset.asset_id)
                    graph[b.asset.asset_id].add(a.asset.asset_id)
        # Prefer the largest complete-link episode rather than consume a pair
        # that would prevent a better three-frame episode. Each seed has at
        # most 16 verified temporal neighbors.
        proposals = set()
        for seed in sorted(graph):
            local = sorted(graph[seed],key=lambda k:(-len(graph[k]),k))
            for neighbor in local:
                clique = [seed,neighbor]
                for other in local:
                    if other not in clique and all(other in graph[k] for k in clique):
                        clique.append(other)
                proposals.add(tuple(sorted(clique)))
        used = set()
        for ids in sorted(proposals,key=lambda x:(-len(x),x)):
            if used.intersection(ids):
                continue
            used.update(ids)
            ranked = _rank([by_id[k] for k in ids],settings)
            identifier = _id("C",ids)
            for k in ids:
                for r in units[_unit(by_id[k])]:
                    rel=r.quality_evidence[KEY]
                    rel.update(compact_shoot_id=identifier,compact_anchors=list(ids),compact_shoot_cap=cap)
                    if r.asset.asset_id==k:
                        rel["compact_rank"]=ranked.index(k)+1
    resolve_compact_choices(records)
