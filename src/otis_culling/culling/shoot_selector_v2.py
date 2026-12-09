"""R2 local caps, direct final replacement, and bounded legacy dependency proof."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from time import perf_counter

from ..diagnostics import timing
from ..core import disposition, _policy_disposition_without_delivery
from ..otis_profiles import shoot_options
from ..sources.fingerprints import FingerprintCancelled
from .scenes import has_deliverable_source
from .variants import family_digest
from .shoot_context_v2 import build_shoot_contexts, _same
from .shoot_evidence_v2 import ShootEpisodeEvidence
from .shoot_rank_v2 import rank_shoot_members
from .shoot_timeline_v2 import build_time_episodes

REASON = "SHOOT_CONTEXT_REDUNDANT"
MAX_DEPS = 128


@dataclass(frozen=True)
class Drop:
    asset_id: str
    target_id: str
    witnesses: tuple[str,...]
    spare_ids: tuple[str,...]
    fallback: bool


@dataclass(frozen=True)
class SelectionPlan:
    survivors: tuple[str,...]
    drops: tuple[Drop,...]
    protected: tuple[str,...]
    witnesses: tuple[str,...]
    spare_links: tuple[tuple[str,str],...]


def _id(row):
    return row.asset.asset_id


def _check(cancel):
    if cancel and cancel():
        raise FingerprintCancelled()


def _base(row,decision=None):
    if not row.quality_evidence.get("policy_result"):
        return disposition(row),None
    return _policy_disposition_without_delivery(row.status,decision or row.decision,row.quality_evidence)


def _valid(row):
    return (has_deliverable_source(row) and family_digest(row) is not None
            and not row.quality_evidence.get("merge_protected")
            and row.quality_evidence.get("variant_observation",{}).get("status")=="MEASURED")


def _legacy(row):
    rel = row.quality_evidence.get("burst_v3",{})
    return rel.get("set_id"),rel.get("representative_id")


def evidence_signature(row):
    """Digest only evidence relevant to stored proof; no raw paths/vectors."""
    q = row.quality_evidence
    data = (_legacy(row),family_digest(row),q.get("subject_policy",{}),
            q.get("effective_scene_intent"),q.get("merge_protected",False),
            q.get("subject_roles_v5",{}),q.get("variant_observation",{}),
            row.face_evidence.get("face_observations",()))
    return sha256(json.dumps(data,sort_keys=True,default=str).encode()).hexdigest()


def independent_keep(row):
    if not _valid(row) or row.decision.override is False:
        return False
    decision = replace(row.decision,override=None)
    action,reason = _base(row,decision)
    return (action=="keep" and reason!="LESS_REVIEW_BEST_AVAILABLE"
            and not row.quality_evidence.get("burst_v3",{}).get("representative_fallback"))


def select_shoot_context(context,rows,evidence,settings,options,legacy_sets,should_cancel=None):
    by_id = {_id(r):r for r in rows if _id(r) in context.member_ids}
    candidates = {k:r for k,r in by_id.items() if _base(r)[0]=="keep"}
    if context.cap_key not in {"solo_cap","duo_cap","group_cap","static_cap"}:
        ids = tuple(sorted(candidates))
        return SelectionPlan(ids,(),ids,(),())
    ranked = rank_shoot_members(context,list(candidates.values()),settings,evidence)
    rankset = set(ranked)
    protected = {k for k,r in candidates.items() if r.decision.override is not None
                 or not _valid(r) or k not in rankset}
    protected.update(k for k,_ in context.protection_reasons if k in candidates)
    # Each unique content unit retains at least one independently valid KEEP.
    units = {k:i for i,unit in enumerate(context.coverage_units) for k in unit}
    selected = set(protected)
    for unit in context.coverage_units:
        avail = [k for k in ranked if k in unit and independent_keep(candidates[k])]
        if avail and not any(k in selected and independent_keep(candidates[k]) for k in unit if k in candidates):
            selected.add(avail[0])
        elif not avail:
            selected.update(k for k in unit if k in candidates)
    for k in ranked:
        if len(selected)>=options[context.cap_key]:
            break
        if independent_keep(candidates[k]):
            selected.add(k)

    def proof(k,target):
        source,peer = candidates[k],candidates[target]
        if (units.get(k)!=units.get(target) or units.get(k) is None
                or not independent_keep(peer) or peer.decision.override is not None):
            return None
        p=evidence.pair(source,peer)
        if not _same(p):
            return None
        witnesses=set(p.witness_ids)|{k,target}
        sid,rep = _legacy(source)
        spares=[]
        if sid:
            members=legacy_sets.get(sid,())
            if len(members)>MAX_DEPS or any(_id(r) not in by_id for r in members):
                return None
            for spare in members:
                spid=_id(spare)
                if spid==k or _legacy(spare)[1]!=k:
                    continue
                if (not _valid(spare) or spare.decision.override is not None
                        or _base(spare)[1] not in {"CONFIRMED_DUPLICATE","SAME_MOMENT"}
                        or units.get(spid)!=units.get(k)):
                    return None
                direct=evidence.pair(spare,peer)
                if not _same(direct):
                    return None
                spares.append(spid)
                witnesses.update(direct.witness_ids)
                witnesses.add(spid)
        fallback=_base(source)[1]=="LESS_REVIEW_BEST_AVAILABLE"
        if fallback and (not sid or rep!=k or not spares):
            return None
        if len(witnesses)>MAX_DEPS or not witnesses<=set(by_id):
            return None
        return Drop(k,target,tuple(sorted(witnesses)),tuple(sorted(spares)),fallback)

    drops=[]
    for k in ranked:
        _check(should_cancel)
        if k in selected:
            continue
        found=None
        for peer in ranked:
            if peer in selected:
                found=proof(k,peer)
                if found:
                    break
        if found:
            drops.append(found)
        else:
            selected.add(k)
            protected.add(k)
    return SelectionPlan(tuple(sorted(selected)),tuple(drops),tuple(sorted(protected)),
                         tuple(sorted({w for d in drops for w in d.witnesses})),
                         tuple((s,d.target_id) for d in drops for s in d.spare_ids))


def _metadata(context,plan,by_id,options):
    data={}
    units = {k:i for i,unit in enumerate(context.coverage_units) for k in unit}
    for k in context.member_ids:
        row=by_id[k]
        sid,rep=_legacy(row)
        data[k]=dict(version=1,selector_version=2,context_id=context.context_id,
                     content_unit_id=f"{context.context_id}-{units[k]}",route=context.route,
                     cap=options[context.cap_key],legacy_set_id=sid,legacy_rep_id=rep,
                     evidence_signature=evidence_signature(row),suspended=False)
    for drop in plan.drops:
        target=by_id[drop.target_id]
        signatures={k:evidence_signature(by_id[k]) for k in drop.witnesses}
        proof=dict(version=1,roster="DIRECT",background="DIRECT",content="SAME_SETUP_ALTERNATIVE",
                   replacement="SAFE",witness_ids=list(drop.witnesses),
                   signatures=signatures,spare_ids=list(drop.spare_ids),
                   fallback_verified=drop.fallback)
        data[drop.asset_id].update(reason=REASON,replacement_asset_id=drop.target_id,
                                  replacement_name=target.asset.path.name,proof=proof)
        for k in drop.spare_ids:
            data[k].update(legacy_representative_id=drop.asset_id,
                           replacement_asset_id=drop.target_id,replacement_name=target.asset.path.name)
    return data


def apply_shoot_selector(records,settings,identity=None,should_cancel=None):
    """Prepare every drop before publishing; cancel leaves no partial V2 decisions."""
    from .delivery_context import _sync, clear_delivery
    start=perf_counter()
    options=shoot_options(settings.decision_policy)
    if not options or not options["enabled"]:
        return
    valid={_id(r) for r in records if _valid(r)}
    if identity is not None and getattr(identity,"cached_only",False):
        valid.intersection_update(getattr(identity,"validated_ids",()))
    by_id={_id(r):r for r in records}
    sets=defaultdict(list)
    for row in records:
        if _legacy(row)[0]:
            sets[_legacy(row)[0]].append(row)
    baseline=sum(_base(r)[0]=="keep" for r in records)
    prepared={}
    stats=Counter()
    for episode in build_time_episodes(records,options,valid,should_cancel):
        stats["episodes"]+=1
        if len(episode)<2:
            stats["singleton_episodes"]+=1
            continue
        evidence=ShootEpisodeEvidence(episode,settings,identity,valid,should_cancel)
        prepare=getattr(evidence,"prepare",None)
        if prepare is not None:
            prepare()
        for context in build_shoot_contexts(episode,evidence,options,should_cancel):
            stats["contexts"]+=1
            stats["observed_contexts"]+=int(context.route=="OBSERVED")
            if len(context.member_ids)<2 or not context.cap_key:
                stats["unverified_contexts"]+=1
                continue
            plan=select_shoot_context(context,episode,evidence,settings,options,sets,should_cancel)
            stats["protected_rows"]+=len(plan.protected)
            if plan.drops:
                prepared.update(_metadata(context,plan,by_id,options))
                stats["selected_contexts"]+=1
                stats["automatic_drops"]+=len(plan.drops)
        stats.update(evidence.stats)
        stats.update(evidence.cache.stats)
    # Revalidate the source families of actual dropped/dependent rows before
    # publication, including cache-hit paths. Do not hash unrelated singletons.
    if prepared and identity is not None and not identity.cached_only:
        from ..workflows.reclassification_evidence import source_matches_saved
        invalid_contexts=set()
        for k,info in prepared.items():
            _check(should_cancel)
            if not timing.measure_call("SHOOT_PUBLISH_SOURCE_VERIFY",source_matches_saved,by_id[k],should_cancel=should_cancel):
                invalid_contexts.add(info["context_id"])
        if invalid_contexts:
            prepared={k:v for k,v in prepared.items() if v["context_id"] not in invalid_contexts}
            stats["stale_contexts"]+=len(invalid_contexts)
    _check(should_cancel)
    for row in records:
        clear_delivery(row)
        row.quality_evidence.pop("delivery_summary_v9",None)
        if _id(row) in prepared:
            row.quality_evidence["delivery_v9"]=prepared[_id(row)]
        _sync(row)
    final=sum(disposition(r)=="keep" for r in records)
    summary=dict(version=1,selector_version=2,selector_revision="R2.1",denominator=len(by_id),baseline_keep=baseline,
                 final_keep=final,automatic_drops=baseline-final,active_drops=baseline-final,
                 target_min=25,target_max=30,
                 selected_contexts=len({v["context_id"] for v in prepared.values() if v.get("reason")==REASON}),
                 counters=dict(stats),
                 elapsed_ms=round((perf_counter()-start)*1000,3))
    timing.mark("SHOOT_SELECTOR_SUMMARY",**summary)
    if records:
        min(records,key=_id).quality_evidence["delivery_summary_v9"]=summary

def reconcile_shoot(records):
    """Validate stored direct dependencies only; never compare images or rerank on an edit."""
    from .delivery_context import _sync
    by_id={_id(r):r for r in records}
    data={k:r.quality_evidence.get("delivery_v9",{}) for k,r in by_id.items()}
    for k,row in by_id.items():
        info=data[k]
        if info.get("selector_version")!=2 or info.get("reason")!=REASON:
            continue
        target_id=info.get("replacement_asset_id")
        target=by_id.get(target_id)
        peer=data.get(target_id,{})
        p=info.get("proof",{})
        if not isinstance(p,dict):
            info["suspended"]=True
            continue
        witnesses=p.get("witness_ids",())
        sigs=p.get("signatures",{})
        spares=p.get("spare_ids",())
        shape=(isinstance(witnesses,(tuple,list)) and isinstance(sigs,dict)
               and isinstance(spares,(list,tuple)) and 2<=len(witnesses)<=MAX_DEPS
               and all(isinstance(w,str) for w in witnesses)
               and all(isinstance(s,str) for s in spares)
               and set(witnesses)==set(sigs) and {k,target_id}<=set(witnesses)
               and set(spares)<=set(witnesses))
        valid=bool(shape and target is not None and target_id!=k
                   and _valid(row) and row.decision.override is None
                   and _base(row)[0]=="keep" and independent_keep(target)
                   and peer.get("selector_version")==2 and not peer.get("reason")
                   and peer.get("context_id")==info.get("context_id")
                   and peer.get("content_unit_id")==info.get("content_unit_id")
                   and info.get("evidence_signature")==evidence_signature(row)
                   and peer.get("evidence_signature")==evidence_signature(target)
                   and all(w in by_id and _valid(by_id[w]) and sigs[w]==evidence_signature(by_id[w])
                           for w in witnesses)
                   and all(by_id[s].decision.override is None
                           and _base(by_id[s])[1] in {"CONFIRMED_DUPLICATE","SAME_MOMENT"}
                           and _legacy(by_id[s])[1]==k
                           and data[s].get("legacy_representative_id")==k
                           and data[s].get("replacement_asset_id")==target_id
                           and data[s].get("context_id")==info.get("context_id")
                           and data[s].get("content_unit_id")==info.get("content_unit_id")
                           for s in spares))
        info["suspended"]=not valid
    for k,row in by_id.items():
        info=data[k]
        if info.get("selector_version")!=2:
            continue
        original=info.get("legacy_representative_id")
        if original:
            rep=data.get(original,{})
            target=by_id.get(info.get("replacement_asset_id"))
            info["suspended"]=not (rep.get("reason")==REASON and rep.get("suspended") is False
                and k in rep.get("proof",{}).get("spare_ids",())
                and rep.get("replacement_asset_id")==info.get("replacement_asset_id")
                and target is not None and disposition(target)=="keep"
                and row.decision.override is None and _legacy(row)[1]==original
                and info.get("evidence_signature")==evidence_signature(row))
        _sync(row)
