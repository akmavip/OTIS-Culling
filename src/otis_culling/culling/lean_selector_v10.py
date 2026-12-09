"""V10 bounded direct selection. Base quality and V1–V3 remain independent."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
from time import perf_counter

from ..core import disposition
from ..diagnostics import timing
from ..otis_profiles import raw_quality_revision_enabled, shoot_options
from .lean_retrieval_v10 import retrieve, eligible, check
from .lean_pair_v10 import LeanPairEvidence, near_capture, valid_source
from .shoot_selector_v2 import _base, _legacy, MAX_DEPS, REASON
from .shoot_selector_v3 import rank_editorial
from .variants import family_digest

KEY = "delivery_v9"


def _id(row):
    return row.asset.asset_id


def signature(row):
    q=row.quality_evidence
    rel={k:v for k,v in q.get("burst_v3",{}).items()
         if k not in {"display_name","peer_name","representative_name","replacement_name"}}
    policy=q.get("policy_result",{})
    value=(family_digest(row),row.status,rel,q.get("subject_policy",{}),
           q.get("effective_scene_intent"),q.get("subject_context",{}),
           q.get("subject_roles_v5",{}),q.get("variant_observation",{}),
           q.get("edge_regions",()),q.get("merge_protected",False),
           policy.get("action"),policy.get("winning"),policy.get("profile",{}),
           row.face_evidence.get("face_observations",()),row.sharpness,
           row.phash.hex() if row.phash else None,row.color_signature,
           sorted(row.decision.issues))
    return sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()


def assert_zero_automatic_review(records):
    for row in records:
        action,reason=_base(row)
        if action=="review" and row.status=="OK" and row.decision.override is None and not row.quality_evidence.get("merge_protected") and reason!="MERGE_SOURCE":
            raise RuntimeError("V10_AUTOMATIC_REVIEW:"+str(_id(row)))


def independent(row):
    action,reason=_base(row)
    return (valid_source(row) and action=="keep" and reason!="LESS_REVIEW_BEST_AVAILABLE"
            and not row.quality_evidence.get("burst_v3",{}).get("representative_fallback"))


def _portrait_replacements(retrieval, by_id, evidence, should_cancel):
    """Fill protected-base slots with local, complete single-person candidates."""
    admitted = set(retrieval.deep_pairs)
    vacant = sum(
        not independent(by_id[a]) or not independent(by_id[b])
        for a, b in admitted
    )
    extras = set()
    if not vacant:
        return extras
    for pair in retrieval.pairs:
        check(should_cancel)
        if pair in admitted or pair not in retrieval.local_pairs:
            continue
        rows = tuple(by_id[key] for key in pair)
        if any(row.face_count != 1 or not independent(row) for row in rows):
            continue
        views = (evidence.subject_view(row) for row in rows)
        if all(view.complete and not view.static and len(view.intended_ids) == 1 for view in views):
            extras.add(pair)
            if len(extras) == vacant:
                break
    return extras


def _improves_focus(measurements):
    focus = measurements.get("focus", ())
    return (isinstance(focus, (tuple, list)) and len(focus) == 2
            and all(type(value) in (int, float) and isfinite(value) for value in focus)
            and 0 < focus[0] < focus[1])


def _prioritize_nearby_groups(retrieval, by_id, evidence, should_cancel):
    """Trade a bounded set of distant slots for local cross-group candidates."""
    deep = set(retrieval.deep_pairs)
    displaced = [pair for pair in reversed(retrieval.deep_pairs) if pair not in retrieval.local_pairs
                 or any(not independent(by_id[key]) for key in pair)]
    added = set()
    for pair in retrieval.pairs:
        check(should_cancel)
        if not displaced or len(added) == 64:
            break
        if pair in deep or pair not in retrieval.local_pairs:
            continue
        a, b = (by_id[key] for key in pair)
        if (not 0 < a.face_count == b.face_count or not near_capture(a,b)
                or not independent(a) or not independent(b)):
            continue
        left, right = _legacy(a)[0], _legacy(b)[0]
        if left and left == right:
            continue
        if all(evidence.subject_view(r).complete for r in (a,b)):
            deep.remove(displaced.pop(0))
            deep.add(pair)
            added.add(pair)
    return deep, added


def _cap(row,evidence,options):
    view=evidence.subject_view(row)
    n=len(view.intended_ids)
    key="static_cap" if view.static else "solo_cap" if n==1 else "duo_cap" if n==2 else "group_cap"
    return options[key]


def _meta(row,context,cap):
    sid,rep=_legacy(row)
    return dict(version=3,selector_version=4,context_id=context,background_id=context,
                content_unit_id=context,cap=cap,legacy_set_id=sid,legacy_rep_id=rep,
                evidence_signature=signature(row),suspended=False)


def _proof(source,target,evidence,sets,by_id):
    k,t=_id(source),_id(target)
    # Preserve an existing fallback rather than risk replacing a protected
    # legacy representative. No new fallback or promotion is introduced.
    if not independent(source) or not independent(target):
        return None
    sid,_=_legacy(source)
    spares=[]
    if sid:
        members=sets.get(sid,())
        if len(members)>MAX_DEPS:
            return None
        for row in members:
            if _id(row)==k or _legacy(row)[1]!=k:
                continue
            if not valid_source(row) or _base(row)[1] not in {"CONFIRMED_DUPLICATE","SAME_MOMENT"}:
                return None
            spares.append(_id(row))
    witnesses=sorted({k,t,*spares})
    if len(witnesses)>MAX_DEPS:
        return None
    direct=[]
    for aid in [k,*sorted(spares)]:
        row=by_id[aid]
        p=evidence.editorial_pair(row,target)
        if p.state!="ALTERNATIVE":
            return None
        bg=evidence.background_pair(row,target)
        roster=evidence.subject_pair(row,target)
        direct.append(dict(source_id=aid,target_id=t,background=bg.state,
                           subject=roster.state,content=p.state,content_basis=p.content_basis,
                           count_state=roster.count_state,physical_route=roster.physical_route))
    return dict(version=3,replacement="SAFE",direct_pairs=direct,
                witness_ids=witnesses,signatures={w:signature(by_id[w]) for w in witnesses},
                spare_ids=sorted(spares),fallback_verified=False)


def apply_shoot_selector_v10(records,settings,identity=None,should_cancel=None,trace=None,*,strategy=None):
    """Prepare all drops, then publish atomically. Connectivity is ranking only."""
    from .delivery_context import _sync,clear_delivery
    start=perf_counter()
    options=shoot_options(settings.decision_policy)
    if not options or not options["enabled"]:
        return
    assert_zero_automatic_review(records)
    by_id={_id(r):r for r in records}
    base={k:_base(r) for k,r in by_id.items()}
    baseline=sum(v[0]=="keep" for v in base.values())
    retrieval=retrieve(records,identity,should_cancel)
    evidence=LeanPairEvidence(records,settings,identity,2*retrieval.eligible_count,
                              should_cancel,trace)
    sets=defaultdict(list)
    for row in records:
        sid,_=_legacy(row)
        if sid:sets[sid].append(row)
    deep=set(retrieval.deep_pairs)
    priority = set()
    if raw_quality_revision_enabled(settings):
        if settings.decision_policy.get("raw_quality_version") in (2, 3):   # v11.19 T4
            deep, priority = _prioritize_nearby_groups(retrieval, by_id, evidence, should_cancel)
        else:
            priority = _portrait_replacements(retrieval, by_id, evidence, should_cancel)
    # Positive directional edges only. No component/transitive substitution.
    incoming=defaultdict(set)
    neighbors=defaultdict(set)
    stats=Counter()
    for a,b in retrieval.pairs:
        check(should_cancel)
        pair = (a, b)
        source=("LOCAL_GLOBAL" if pair in retrieval.local_pairs and pair in retrieval.global_pairs
                else "LOCAL" if pair in retrieval.local_pairs else "GLOBAL")
        admitted = pair in deep or pair in priority
        if trace:
            trace.emit("V10_RETRIEVAL",pair,source=source,state="QUEUED" if admitted else "HOLD",
                       reason="CANDIDATE" if admitted else "ORB_BUDGET")
        if not admitted:
            stats["BUDGET_HOLD"]+=1
            continue
        if not independent(by_id[a]) or not independent(by_id[b]):
            stats["PROTECTED_BASE"]+=1
            continue
        for x,y in ((a,b),(b,a)):
            proof=evidence.editorial_pair(by_id[x],by_id[y])
            stats[proof.reason]+=1
            if proof.state=="ALTERNATIVE":
                if pair in priority and not _improves_focus(proof.measurements):
                    stats["REPLACEMENT_QUALITY_HOLD"] += 1
                    continue
                # Spend the same bounded budget on direct legacy dependencies
                # immediately after a positive candidate, before later ORB pairs.
                # No extra refill and no transitive witness substitution.
                sid,_=_legacy(by_id[x])
                if sid and any(_id(r)!=x and _legacy(r)[1]==x for r in sets[sid]):
                    if _proof(by_id[x],by_id[y],evidence,sets,by_id) is None:
                        stats["DEPENDENCY_HOLD"]+=1
                        continue
                incoming[y].add(x)
                neighbors[x].add(y);neighbors[y].add(x)
    ranked=[]
    seen=set()
    # Components are only a bounded ranking input; every drop must use its
    # own direct edge to an independent final target.
    for root in sorted(neighbors):
        if root in seen:continue
        stack=[root];seen.add(root);component=[]
        while stack:
            check(should_cancel)
            k=stack.pop();component.append(k)
            for n in sorted(neighbors[k]-seen):
                seen.add(n);stack.append(n)
        rows=[by_id[k] for k in component]
        order=list(rank_editorial(rows,evidence))
        # Static observations have no face focus; use measured sharpness.
        static=[r for r in rows if evidence.subject_view(r).static and
                type(r.sharpness) in (int,float) and isfinite(r.sharpness)]
        order.extend(_id(r) for r in sorted(static,key=lambda r:(-r.sharpness,_id(r))))
        ranked.extend(order)
    prepared={};selected=set();dropped=set();reserved=set()
    index={k:i for i,k in enumerate(ranked)}
    for target_id in ranked:
        check(should_cancel)
        if target_id in dropped or target_id in selected:continue
        target=by_id[target_id]
        selected.add(target_id)
        cap=_cap(target,evidence,options)
        context="v10-"+sha256(str(target_id).encode()).hexdigest()[:20]
        candidates=sorted((k for k in incoming[target_id] if k in index and index[k]>index[target_id]
                           and k not in selected and k not in dropped),key=index.get)
        # Cap counts the anchor plus directly supported additional survivors.
        for k in candidates[:max(0,cap-1)]:
            selected.add(k)
        for k in candidates[max(0,cap-1):]:
            check(should_cancel)
            if k in selected or k in dropped:continue
            row=by_id[k]
            proof=_proof(row,target,evidence,sets,by_id)
            if proof is None or set(proof["spare_ids"])&reserved:
                continue
            reserved.update(proof["spare_ids"])
            dropped.add(k)
            prepared.setdefault(target_id,_meta(target,context,cap))
            prepared[k]=dict(_meta(row,context,cap),reason=REASON,replacement_asset_id=target_id,
                             replacement_name=target.asset.path.name,proof=proof)
            for sid in proof["spare_ids"]:
                prepared[sid]=dict(_meta(by_id[sid],context,cap),legacy_representative_id=k,
                                   replacement_asset_id=target_id,replacement_name=target.asset.path.name)
    invalid=set()
    for k,info in prepared.items():
        check(should_cancel)
        if not evidence.source(by_id[k],refresh=True):
            invalid.add(info["context_id"])
    prepared={k:v for k,v in prepared.items() if v["context_id"] not in invalid}
    check(should_cancel)
    # No mutation until validation and cancellation checks have finished.
    for row in records:
        k=_id(row)
        clear_delivery(row)
        row.quality_evidence.pop("delivery_summary_v9",None)
        if k in prepared:row.quality_evidence[KEY]=prepared[k]
        _sync(row)
        if trace:
            info=prepared.get(k,{})
            reason=(info.get("reason") or ("BASE_"+str(base[k][0]).upper() if base[k][0]!="keep"
                     else "PUBLISH_SOURCE_HOLD" if k in dropped else "KEEP_NO_DIRECT_REPLACEMENT"))
            trace.emit("SELECTION_DECISION",(k,),base_action=base[k][0],final_action=disposition(row),
                       reason=reason,context_id=info.get("context_id"),target_id=info.get("replacement_asset_id"),
                       witness_ids=info.get("proof",{}).get("witness_ids",[]),
                       status="PUBLISHED" if info else "BASE")
    final=sum(disposition(r)=="keep" for r in records)
    summary=dict(version=3,selector_version=4,selector_revision="V10",denominator=len(records),
                 baseline_keep=baseline,final_keep=final,automatic_drops=baseline-final,active_drops=baseline-final,
                 target_min=25,target_max=30,selected_contexts=len({v["context_id"] for v in prepared.values() if v.get("reason")==REASON}),
                 candidate_pairs=len(retrieval.pairs),score_ops=retrieval.score_ops,deep_attempts=evidence.attempts,
                 eligible_count=retrieval.eligible_count,dino_count=retrieval.dino_count,
                 stats=dict(stats),elapsed_ms=round((perf_counter()-start)*1000,2))
    if records:records[0].quality_evidence["delivery_summary_v9"]=summary
    timing.mark("V10_PREVIEW_STORE",**evidence.flush_previews())
    timing.mark("DELIVERY_SELECTION_SUMMARY",**summary)


def reconcile_shoot_v10(records):
    """Invalidate the whole direct closure on stale/missing/manual dependencies."""
    from ..core import valid_delivery_proof_v4,_v10_delivery_profile
    from .delivery_context import _sync
    by_id={_id(r):r for r in records}
    data={k:r.quality_evidence.get(KEY,{}) for k,r in by_id.items()}
    for k,row in by_id.items():
        info=data[k]
        if info.get("selector_version")!=4 or info.get("reason")!=REASON:continue
        if not valid_delivery_proof_v4(k,info,_base(row)[1]):
            info["suspended"]=True;continue
        p=info["proof"];t=info["replacement_asset_id"]
        target=by_id.get(t);peer=data.get(t,{})
        same=lambda d: all(d.get(f)==info.get(f) for f in ("context_id","background_id","content_unit_id"))
        valid=(target is not None and independent(row) and independent(target)
               and all(_v10_delivery_profile(r.quality_evidence.get("policy_result",{}).get("profile",{})) for r in (row,target))
               and peer.get("version")==3 and peer.get("selector_version")==4 and not peer.get("reason") and same(peer)
               and peer.get("evidence_signature")==signature(target)
               and all(w in by_id and valid_source(by_id[w]) and signature(by_id[w])==p["signatures"][w] for w in p["witness_ids"])
               and all(_legacy(by_id[s])[1]==k and _base(by_id[s])[1] in {"CONFIRMED_DUPLICATE","SAME_MOMENT"}
                       and data[s].get("legacy_representative_id")==k and data[s].get("replacement_asset_id")==t and same(data[s]) for s in p["spare_ids"]))
        info["suspended"]=not valid
    for k,row in by_id.items():
        info=data[k]
        if info.get("selector_version")!=4:continue
        original=info.get("legacy_representative_id")
        if isinstance(original,str) and original:
            rep=data.get(original,{});proof=rep.get("proof",{})
            info["suspended"]=not (rep.get("reason")==REASON and rep.get("suspended") is False
                and isinstance(proof,dict) and isinstance(proof.get("spare_ids"),(tuple,list)) and k in proof["spare_ids"]
                and rep.get("replacement_asset_id")==info.get("replacement_asset_id")
                and info.get("evidence_signature")==signature(row))
        _sync(row)
