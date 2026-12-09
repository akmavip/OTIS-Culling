"""V9_PHASE2: bounded episode and pose selection after legacy duplicate policy.

The selector only narrows definitive KEEP, never promotes technical/review/reject.
Private face vectors are ephemeral; only local relation IDs and decisions persist.
"""
from __future__ import annotations

from collections import defaultdict, Counter
from hashlib import sha256
from math import dist, isfinite
from copy import deepcopy

from ..analysis import hamming_distance256
from ..diagnostics import timing
from ..core import policy_disposition, disposition
from ..models.delivery_roster import complete_match, bridged_occlusion
from ..models.embeddings import saved_pair
from ..otis_profiles import delivery_enabled, delivery_options, delivery_selector_version
from ..sources.capture_timeline import chronological_runs
from ..sources.fingerprints import FingerprintCancelled
from .scenes import has_deliverable_source
from .variants import family_digest, _frame_distance, _vector_distance
from .ranker import rank_group

KEY = "delivery_v9"
ROSTER = "delivery_roster_v9"
REASONS = {"SMALL_POSE_VARIANT", "CONTEXT_CAP", "DELIVERY_BUDGET"}
MAX_CONTEXT = 64
MAX_SPARE_LINKS = 128
MAX_ORB_PER_EPISODE = 6


def _id(prefix, ids):
    return prefix + "-" + sha256("\0".join(sorted(ids)).encode()).hexdigest()[:16]


def _key(row):
    return row.asset.asset_id


def _check(cancel):
    if cancel and cancel():
        raise FingerprintCancelled()


def _sync(row):
    policy = row.quality_evidence.get("policy_result")
    if policy:
        action, reason = policy_disposition(row.status, row.decision, row.quality_evidence)
        policy.update(final_action=action, final_reason=reason)


def clear_delivery(row):
    row.quality_evidence.pop(KEY, None)
    _sync(row)


def _valid(row):
    return (has_deliverable_source(row) and not row.quality_evidence.get("merge_protected")
            and row.quality_evidence.get("variant_observation", {}).get("status") == "MEASURED"
            and family_digest(row) is not None and row.quality_evidence.get(ROSTER, {}).get("kind")
            in {"SOLO","DUO","GROUP","SCENE"})


def _visual(a, b, *, scene=False):
    if not a.phash or not b.phash or not a.color_signature or not b.color_signature:
        return False
    if len(a.phash) != 32 or len(b.phash) != 32 or len(a.color_signature) != len(b.color_signature):
        return False
    color = dist(a.color_signature,b.color_signature)
    if not isfinite(color):
        return False
    h = hamming_distance256(a.phash,b.phash)
    frame = _frame_distance(a.quality_evidence["variant_observation"],b.quality_evidence["variant_observation"])
    # No-person scenes require stronger object/layout agreement; DINO alone
    # must not make rings and flowers, or different guests, interchangeable.
    if scene:
        return h <= 20 and color <= 24 and frame is not None and frame[0] <= 12 and frame[1] <= 45
    return (h <= 40 and color <= 35 and frame is not None and frame[0] <= 24
            or color <= 50 and saved_pair(a,b))


def _body(row, fid):
    info = row.quality_evidence[ROSTER]
    bid = info["linked"].get(fid)
    if not bid or not bid.startswith("body-"):
        return None
    people = row.quality_evidence["variant_observation"].get("people",[])
    try:
        return people[int(bid[5:])]
    except (ValueError,IndexError):
        return None


def _pose_relation(a,b,pairs):
    """Minor/major or unknown; abrupt action differences are a boundary."""
    if not pairs:  # verified object/scene, no human pose
        return "MINOR"
    minor = True
    for x,y in pairs.items():
        p,q = _body(a,x),_body(b,y)
        if not p or not q:
            return "UNKNOWN"
        pp,qq=p.get("pose",{}),q.get("pose",{})
        # normalized shoulder coordinates. Missing limbs are not equality.
        upper = [_vector_distance(pp.get(j),qq.get(j)) for j in ("11","12","13","14")]
        if any(v is None for v in upper):
            return "UNKNOWN"
        hips = [_vector_distance(pp.get(j),qq.get(j)) for j in ("23","24")]
        wrists = [_vector_distance(pp.get(j),qq.get(j)) for j in ("15","16")]
        if any(v is None for v in wrists):
            return "UNKNOWN"
        if max(upper) > .65 or max(wrists) > 1.15 or any(v is not None and v > .7 for v in hips):
            return "ACTION_BOUNDARY"
        box_a,box_b=p.get("region"),q.get("region")
        if not box_a or not box_b or min(box_a[2],box_a[3],box_b[2],box_b[3])<=0:
            return "UNKNOWN"
        scale=max(box_a[3]/box_b[3],box_b[3]/box_a[3])
        if max(upper)>.24 or max(wrists)>.48 or scale>1.4 or any(v is not None and v>.30 for v in hips):
            minor=False
    return "MINOR" if minor else "MAJOR"


class EpisodeEvidence(dict):
    """Private local comparison cache, bounded to the active episode."""
    def __init__(self, cancel, allow_orb=True, reasons=None, identity=None):
        super().__init__()
        self.proofs = {}
        self.orb_remaining = MAX_ORB_PER_EPISODE if allow_orb else 0
        self.cancel = cancel
        self.reasons = reasons
        self.identity = identity

    def note(self, reason):
        if self.reasons is not None:
            self.reasons[reason] += 1

    @timing.timed("DELIVERY_ORB")
    def geometry(self,a,b):
        key=tuple(sorted((_key(a),_key(b))))
        if key in self.proofs:
            return self.proofs[key]
        if not self.orb_remaining:
            return False
        self.orb_remaining-=1
        _check(self.cancel)
        good=False
        try:
            from PIL import Image
            from io import BytesIO
            import numpy as np
            import cv2
            from .geometric_match import verify_pair_geometry
            previews=[]
            for r in (a,b):
                if not r.thumbnail_png or len(r.thumbnail_png)>4_000_000:
                    break
                with Image.open(BytesIO(r.thumbnail_png)) as im:
                    if max(im.size)>640:
                        break
                    previews.append(np.asarray(im.convert("RGB")))
            if len(previews)==2:
                proof=verify_pair_geometry(*previews,config={"allow_sift":False},should_cancel=self.cancel)
                good=proof["status"]=="VERIFIED"
        except FingerprintCancelled:
            raise
        except (OSError, ValueError, RuntimeError, cv2.error):
            pass
        self.proofs[key]=good
        return good


def _relation(a,b,vectors):
    def blocked(reason):
        if isinstance(vectors,EpisodeEvidence):
            vectors.note(reason)
        return None
    if not _valid(a) or not _valid(b):
        return blocked("INVALID_OR_UNKNOWN_ROSTER")
    ra,rb=a.quality_evidence[ROSTER],b.quality_evidence[ROSTER]
    pairs=complete_match(ra,rb,vectors.get(_key(a),{}),vectors.get(_key(b),{}))
    if pairs is None:
        if ra["missing"] or rb["missing"]:
            return blocked("MISSING_SUBJECT")
        if ra["actual_count"] != rb["actual_count"]:
            return blocked("ROSTER_COUNT_DIFF")
        if any(k not in vectors.get(_key(a),{}) for k in ra["faces"]) or any(k not in vectors.get(_key(b),{}) for k in rb["faces"]):
            return blocked("IDENTITY_VECTOR_MISSING")
        return blocked("IDENTITY_NOT_MATCHED")
    if a.quality_evidence.get("effective_scene_intent") != b.quality_evidence.get("effective_scene_intent"):
        return blocked("INTENT_DIFF")
    pose=_pose_relation(a,b,pairs)
    if pose not in {"MINOR","MAJOR"}:
        return blocked("POSE_"+pose)
    visual=_visual(a,b,scene=ra["kind"]=="SCENE")
    if (not visual and pairs and isinstance(vectors,EpisodeEvidence) and vectors.identity is not None
            and a.color_signature and b.color_signature and len(a.color_signature)==len(b.color_signature)
            and dist(a.color_signature,b.color_signature)<=50):
        cached_pair=getattr(vectors.identity,"cached_visual_pair",None)
        if cached_pair is not None and cached_pair(a,b):
            visual=True
            vectors.note("CACHED_VISUAL_MATCH")
    if not visual:
        # Bounded ORB only on ambiguous person pairs with independent SFace
        # matches and color corroboration. Never use backdrop alone for identity.
        if (not pairs or not isinstance(vectors,EpisodeEvidence)
                or not a.color_signature or not b.color_signature
                or len(a.color_signature)!=len(b.color_signature)
                or dist(a.color_signature,b.color_signature)>45
                or not vectors.geometry(a,b)):
            return blocked("VISUAL_UNVERIFIED")
    return pose


def _contexts(records,options,identity,cancel,reasons=None):
    validated=getattr(identity,"validated_ids",None)
    # Refilter may not trust an old snapshot without current source/model evidence.
    # Keep invalid rows as boundaries instead of filtering them out of the timeline.
    for stream in chronological_runs(records):
        if reasons is not None and len(stream)==1:
            reasons["NO_CAPTURE_CLOCK" if stream[0][0] is None else "SINGLE_CLOCK_STREAM"]+=1
        # Bound vectors to active chronological episode; do not retain album-wide arrays.
        active=[]
        vectors=EpisodeEvidence(cancel, identity is not None and not identity.cached_only,reasons,identity)
        def load(row):
            k=_key(row)
            if k not in vectors:
                vectors[k]=identity.collect(row) if identity is not None and _valid(row) else {}
        i=0
        while i<len(stream):
            _check(cancel)
            sec,row=stream[i]
            if validated is not None and _key(row) not in validated:
                if active:
                    yield [r for _,r in active],vectors
                active=[]
                vectors=EpisodeEvidence(cancel,False,reasons,identity)
                i+=1
                continue
            if not active:
                active=[(sec,row)]
                i+=1
                continue
            start,anchor=active[0]
            prev,last=active[-1]
            def within(t):
                return (None not in (start,prev,t) and 0<=t-prev<=options["context_gap_s"]
                        and 0<=t-start<=options["context_max_span_s"])
            if len(active)<MAX_CONTEXT and within(sec) and _valid(anchor) and _valid(last) and _valid(row):
                load(anchor); load(last); load(row)
            if not within(sec):
                vectors.note("TIME_BOUNDARY")
            if (len(active)<MAX_CONTEXT and within(sec)
                    and _relation(anchor,row,vectors) and _relation(last,row,vectors)):
                active.append((sec,row))
                i+=1
                continue
            # A single obscured face is permitted as boundary evidence only
            # when the next frame directly confirms the same complete roster.
            if len(active)+2<=MAX_CONTEXT and within(sec) and i+1<len(stream) and _valid(row):
                t,next_row=stream[i+1]
                if within(t) and t-sec<=options["context_gap_s"] and _valid(anchor) and _valid(last) and _valid(next_row) and (validated is None or _key(next_row) in validated):
                    load(anchor); load(last); load(row); load(next_row)
                if ((validated is None or _key(next_row) in validated) and within(t) and t-sec<=options["context_gap_s"] and _relation(anchor,next_row,vectors)
                        and _relation(last,next_row,vectors)
                        and _visual(last,row) and _visual(row,next_row)
                        and bridged_occlusion(last.quality_evidence[ROSTER],row.quality_evidence[ROSTER],
                            next_row.quality_evidence[ROSTER],vectors[_key(last)],vectors[_key(row)],vectors[_key(next_row)])):
                    active.extend(((sec,row),(t,next_row)))
                    i+=2
                    continue
            yield [r for _,r in active], vectors
            previous=vectors.get(_key(row))
            vectors=EpisodeEvidence(cancel, identity is not None and not identity.cached_only,reasons,identity)
            if previous is not None:
                vectors[_key(row)]=previous
            active=[(sec,row)]
            i+=1
        if active:
            yield [r for _,r in active],vectors


def _rank(rows,settings):
    preferences = {}
    from .scenes import clean_portrait_preferences
    if rows and all(r.quality_evidence.get("burst_v3") for r in rows) and len({r.decision.group_id for r in rows}) == 1:
        preferences=clean_portrait_preferences(rows,settings)
    return [r.asset_id for r in rank_group(rows,settings,editorial=True,preferences=preferences)]


def _set_id(r):
    return r.quality_evidence.get("burst_v3",{}).get("set_id")


def _replacement_eligible(r):
    from ..core import _policy_disposition_without_delivery
    if r.decision.override is True:
        from dataclasses import replace
        return _policy_disposition_without_delivery(r.status,replace(r.decision,override=None),r.quality_evidence)[0]=="keep"
    return disposition(r)=="keep"


def _direct_replacement(r,peer,vectors,sets):
    if not _replacement_eligible(peer) or not _relation(r,peer,vectors):
        return False
    # A rejected legacy spare must also have direct context proof to the
    # final kept replacement. Do not retarget technical/manual rejections.
    sid=_set_id(r)
    for spare in sets.get(sid,()) if sid else ():
        if (_key(spare)!=_key(r) and spare.decision.override is None
                and spare.quality_evidence.get("burst_v3",{}).get("representative_id")==_key(r)
                and policy_disposition(spare.status,spare.decision,spare.quality_evidence)[1]
                in {"CONFIRMED_DUPLICATE","SAME_MOMENT"}
                and not _relation(spare,peer,vectors)):
            return False
    return True


def _select_context(rows,vectors,settings,options,sets,cancel):
    if len(rows)<2 or not _valid(rows[0]):
        return None
    by_id={_key(r):r for r in rows}
    roster=rows[0].quality_evidence[ROSTER]
    # Every selectable representative is directly verified to the anchor.
    # Unknown/occluded eligible records remain protected independently.
    candidates=[r for r in rows if disposition(r)=="keep"]
    verified=[r for r in candidates if _valid(r) and
              (r is rows[0] or _relation(rows[0],r,vectors))]
    verified_ids={_key(r) for r in verified}
    protected={_key(r) for r in candidates if r.decision.override is True or _key(r) not in verified_ids}
    for r in verified:
        sid=_set_id(r)
        # A legacy set crossing contexts cannot have its representative
        # silently removed. Bound dependencies before any automatic drop.
        if sid and (len(sets[sid])>MAX_SPARE_LINKS or any(_key(s) not in by_id for s in sets[sid])):
            protected.add(_key(r))
        if r.quality_evidence.get("burst_v3",{}).get("representative_fallback"):
            protected.add(_key(r))
        if r.quality_evidence.get(ROSTER,{}).get("missing"):
            protected.add(_key(r))
    eligible=[r for r in verified if _key(r) not in protected]
    if len(verified)<2 or not eligible:
        return None
    ranked=_rank(verified,settings)
    if not ranked:
        return None
    protected.update(_key(r) for r in verified if _key(r) not in ranked)
    # Complete-link pose groups (bounded by MAX_CONTEXT). Unknown is never
    # interpreted as a small difference or grounds for rejection.
    poses=[]
    for r in verified:
        _check(cancel)
        match=next((g for g in poses if all(_relation(r,peer,vectors)=="MINOR" for peer in g)),None)
        if match is None:
            poses.append([r])
        else:
            match.append(r)
    pose_of={}
    winners=set(protected)
    for g in poses:
        ids={_key(r) for r in g}
        pid=_id("pose",ids)
        pose_of.update({k:pid for k in ids})
        if not ids & protected:
            first=next((k for k in ranked if k in ids),None)
            if first:
                winners.add(first)
    cap=options[{"SOLO":"solo_cap","DUO":"duo_cap","GROUP":"group_scene_cap","SCENE":"group_scene_cap"}[roster["kind"]]]
    selected=set(protected)
    for k in ranked:
        if k in winners and k not in selected and len(selected)<cap:
            selected.add(k)
    if not selected or not (selected & set(ranked)):
        return None
    # Only drop if there is a direct verified kept peer, not just a chain
    # through the context anchor or another dropped pose representative.
    drops={}
    for r in eligible:
        k=_key(r)
        if k in selected:
            continue
        peers=[p for p in ranked if p in selected and p in by_id and _direct_replacement(r,by_id[p],vectors,sets)]
        if not peers:
            selected.add(k)
            continue
        same=[p for p in peers if pose_of.get(p)==pose_of.get(k) and _relation(r,by_id[p],vectors)=="MINOR"]
        drops[k]=("SMALL_POSE_VARIANT" if same else "CONTEXT_CAP", (same or peers)[0])
    # Optional budget trims only an extra pose with direct proof to a
    # mandatory selected representative. Save only bounded IDs, no vectors.
    mandatory=set(protected)
    mandatory.update([next(k for k in ranked if k in selected)])
    alternatives={}
    for k in selected-mandatory:
        if k not in by_id:
            continue
        peer=next((p for p in ranked if p in mandatory and p in by_id and _direct_replacement(by_id[k],by_id[p],vectors,sets)
                   and all(_direct_replacement(by_id[d],by_id[p],vectors,sets) for d,(_,t) in drops.items() if t==k)),None)
        if peer:
            alternatives[k]=peer
    context=_id("ctx",by_id)
    return dict(rows=rows, by_id=by_id,context=context,kind=roster["kind"],count=roster["actual_count"],
                cap=cap,ranked=ranked,pose_of=pose_of,selected=selected,drops=drops,alternatives=alternatives)


def _publish(plan,options,sets):
    by_id=plan["by_id"]
    ranks={k:i+1 for i,k in enumerate(plan["ranked"])}
    for r in plan["rows"]:
        k=_key(r)
        d=dict(version=1,context_id=plan["context"],pose_group_id=plan["pose_of"].get(k),
               roster_type=plan["kind"],roster_confidence="VERIFIED_CONTEXT",
               actual_count=plan["count"],visible_count=r.quality_evidence[ROSTER]["visible_count"],
               cap=plan["cap"],rank=ranks.get(k),options=deepcopy(options),
               legacy_set_id=_set_id(r),
               legacy_rep_id=r.quality_evidence.get("burst_v3",{}).get("representative_id"))
        if k in plan["drops"]:
            reason,peer=plan["drops"][k]
            d.update(reason=reason,replacement_asset_id=peer,replacement_name=by_id[peer].asset.path.name)
        r.quality_evidence[KEY]=d
    # Keep original duplicate set ID/reason, but show direct final replacement.
    for k,(_,peer) in plan["drops"].items():
        sid=_set_id(by_id[k])
        for spare in sets.get(sid,()) if sid else ():
            if (_key(spare)!=k and spare.decision.override is None
                    and policy_disposition(spare.status,spare.decision,spare.quality_evidence)[1]
                    in {"CONFIRMED_DUPLICATE","SAME_MOMENT"}):
                rel=spare.quality_evidence.get("burst_v3",{})
                if rel.get("representative_id")==k:
                    spare.quality_evidence[KEY].update(legacy_representative_id=k,
                        replacement_asset_id=peer,replacement_name=by_id[peer].asset.path.name)
    for r in plan["rows"]:
        _sync(r)


def apply_delivery_contexts(records,settings,identity=None,should_cancel=None,*,strategy=None):
    if delivery_selector_version(settings.decision_policy) == 4:
        if delivery_enabled(settings):
            from .lean_selector_v10 import apply_shoot_selector_v10
            from ..diagnostics.timing import current_shoot_trace
            return apply_shoot_selector_v10(records,settings,identity,should_cancel,current_shoot_trace(),strategy=strategy)
        for row in records:
            clear_delivery(row)
            row.quality_evidence.pop("delivery_summary_v9",None)
        return
    if delivery_selector_version(settings.decision_policy) == 3:
        if delivery_enabled(settings):
            from .shoot_selector_v3 import apply_shoot_selector_v3
            from ..diagnostics.timing import current_shoot_trace
            return apply_shoot_selector_v3(records,settings,identity,should_cancel,
                                           trace=current_shoot_trace(),strategy=strategy)
        for r in records:
            clear_delivery(r)
            r.quality_evidence.pop("delivery_summary_v9",None)
        return
    if delivery_selector_version(settings.decision_policy) == 2:
        if delivery_enabled(settings):
            from .shoot_selector_v2 import apply_shoot_selector
            return apply_shoot_selector(records,settings,identity,should_cancel)
        for r in records:
            clear_delivery(r)
            r.quality_evidence.pop("delivery_summary_v9",None)
        return
    for r in records:
        clear_delivery(r)
        r.quality_evidence.pop("delivery_summary_v9",None)
    if not delivery_enabled(settings):
        return
    options=delivery_options(settings.decision_policy)
    sets=defaultdict(list)
    for r in records:
        if _set_id(r):
            sets[_set_id(r)].append(r)
    plans=[]
    reasons=Counter()
    context_sizes=Counter()
    for rows,vectors in _contexts(records,options,identity,should_cancel,reasons):
        context_sizes["single" if len(rows)==1 else "multi"]+=1
        _check(should_cancel)
        plan=_select_context(rows,vectors,settings,options,sets,should_cancel)
        if plan:
            plans.append(plan)
        elif len(rows)>1:
            reasons["NO_SELECTABLE_CONTEXT"]+=1
    denominator=len({_key(r) for r in records})
    baseline=sum(disposition(r)=="keep" for r in records)
    kept=baseline-sum(len(p["drops"]) for p in plans)
    upper=denominator*options["target_max_percent"]//100
    lower=(denominator*options["target_min_percent"]+99)//100
    # Do not remove last coverage or rank incomparable subjects globally.
    # Round-robin by stable context ID; within each use worst local rank first.
    ordered=sorted(plans,key=lambda p:p["context"])
    while kept>upper and kept>lower:
        changed=False
        for p in ordered:
            _check(should_cancel)
            k=next((k for k in reversed(p["ranked"]) if k in p["alternatives"]),None)
            if k is None:
                continue
            peer=p["alternatives"].pop(k)
            p["drops"]={d:("DELIVERY_BUDGET" if target==k else reason,peer if target==k else target)
                        for d,(reason,target) in p["drops"].items()}
            p["drops"][k]=("DELIVERY_BUDGET",peer)
            p["selected"].remove(k)
            kept-=1
            changed=True
            if kept<=upper or kept<=lower:
                break
        if not changed:
            break
    _check(should_cancel)
    for p in plans:
        _publish(p,options,sets)
    final=sum(disposition(r)=="keep" for r in records)
    summary=dict(version=1,denominator=denominator,final_keep=final,baseline_keep=baseline,
                 target_min=options["target_min_percent"],target_max=options["target_max_percent"],
                 selected_contexts=len(plans), automatic_drops=baseline-final,
                 clock_valid=sum(r.asset.capture_clock is not None for r in records),
                 context_sizes=dict(context_sizes), blocked_relation_calls=dict(reasons),
                 reason="NO_SAFE_EXTRA" if final>upper else "NO_DUPLICATE_FILL" if final<lower else "WITHIN_SOFT_RANGE")
    # One deterministic run-level summary; no per-record copy of album IDs.
    timing.mark("DELIVERY_SUMMARY", **summary)
    if records:
        min(records,key=_key).quality_evidence["delivery_summary_v9"]=summary

def _base(row):
    from ..core import _policy_disposition_without_delivery
    if not row.quality_evidence.get("policy_result"):
        return disposition(row), None
    return _policy_disposition_without_delivery(row.status,row.decision,row.quality_evidence)


def _signature(row):
    return (_set_id(row),row.quality_evidence.get("burst_v3",{}).get("representative_id"))


def reconcile_delivery(records):
    """Recheck stored direct evidence after manual locks, without new comparisons.

    Never rerank an unrelated context. Suspension retains proof for Undo/Redo;
    structural scene/role/merge refresh uses explicit invalidation instead.
    """
    by_id={_key(r):r for r in records}
    v2=[r for r in records if r.quality_evidence.get(KEY,{}).get("selector_version")==2]
    if v2:
        from .shoot_selector_v2 import reconcile_shoot
        reconcile_shoot(records)
    if any(r.quality_evidence.get(KEY,{}).get("selector_version")==3 for r in records):
        from .shoot_selector_v3 import reconcile_shoot_v3
        reconcile_shoot_v3(records)
    if any(r.quality_evidence.get(KEY,{}).get("selector_version")==4 for r in records):
        from .lean_selector_v10 import reconcile_shoot_v10
        reconcile_shoot_v10(records)
    rows=[r for r in records if r.quality_evidence.get(KEY)
          and r.quality_evidence[KEY].get("selector_version") not in (2,3,4)]
    for r in rows:
        data=r.quality_evidence[KEY]
        if data.get("reason") not in REASONS:
            continue
        target=by_id.get(data.get("replacement_asset_id"))
        peer=target.quality_evidence.get(KEY,{}) if target else {}
        valid=(target is not None and target is not r and peer.get("context_id")==data.get("context_id")
               and _base(r)[0]=="keep" and r.decision.override is None
               and _base(target)[0]=="keep" and not target.quality_evidence.get("merge_protected")
               and not peer.get("reason") and _replacement_eligible(target)
               and _signature(r)==(data.get("legacy_set_id"),data.get("legacy_rep_id"))
               and _signature(target)==(peer.get("legacy_set_id"),peer.get("legacy_rep_id")))
        data["suspended"]=not valid
    for r in rows:
        data=r.quality_evidence[KEY]
        original=data.get("legacy_representative_id")
        if original:
            rep=by_id.get(original)
            target=by_id.get(data.get("replacement_asset_id"))
            info=rep.quality_evidence.get(KEY,{}) if rep else {}
            data["suspended"]=not (rep and target and info.get("reason") in REASONS
                and not info.get("suspended") and _signature(r)[1]==original
                and info.get("replacement_asset_id")==_key(target) and disposition(target)=="keep")
        _sync(r)


def delivery_closure(records, staged):
    """Linear index + dependency BFS for context, legacy set and replacement."""
    from collections import deque
    originals={_key(r):r for r in records}
    changes={_key(r):r for r in staged}
    relation_index=defaultdict(set)
    links=defaultdict(set)
    keys_by_id=defaultdict(set)
    for r in (*originals.values(),*changes.values()):
        k=_key(r)
        data=r.quality_evidence.get(KEY,{})
        if data.get("selector_version") in (3,4):
            data={**data,"context_id":data.get("context_id") if isinstance(data.get("context_id"),str) else None,
                  "replacement_asset_id":data.get("replacement_asset_id") if isinstance(data.get("replacement_asset_id"),str) else None}
        if data.get("context_id"):
            keys_by_id[k].add(("context",data["context_id"]))
        if _set_id(r):
            keys_by_id[k].add(("set",_set_id(r)))
        if data.get("replacement_asset_id"):
            target=data["replacement_asset_id"]
            links[k].add(target)
            links[target].add(k)
        if data.get("selector_version")==2:
            for witness in data.get("proof",{}).get("witness_ids",())[:128]:
                if isinstance(witness,str):
                    links[k].add(witness)
                    links[witness].add(k)
        elif data.get("selector_version") in (3,4):
            proof=data.get("proof")
            witnesses=proof.get("witness_ids") if isinstance(proof,dict) else None
            if isinstance(witnesses,(list,tuple)) and len(witnesses)<=128:
                for witness in witnesses:
                    if isinstance(witness,str):
                        links[k].add(witness)
                        links[witness].add(k)
    for k,keys in keys_by_id.items():
        for key in keys:
            relation_index[key].add(k)
    queue=deque(changes)
    seen=set(changes)
    expanded=set()
    while queue:
        k=queue.popleft()
        neighbors=set(links[k])
        for key in keys_by_id[k]-expanded:
            expanded.add(key)
            neighbors.update(relation_index[key])
        for other in neighbors-seen:
            if other in originals or other in changes:
                seen.add(other)
                queue.append(other)
    return seen


def stage_delivery_changes(records, staged, *, invalidate=False, existing=()):
    """Clone affected rows before writes, preserve original run snapshot.

    If a local scene/subject/merge edit changes evidence, invalidate only
    the entire old dependent context, not a newly re-ranked partial scene.
    """
    staged=list(staged)
    changes={_key(r):r for r in existing}
    changes.update((_key(r),r) for r in staged)
    if not staged:
        return list(changes.values())
    originals={_key(r):r for r in records}
    affected=delivery_closure(records,staged)
    has_context=any((changes.get(k) or originals.get(k)).quality_evidence.get(KEY)
               or (originals.get(k) is not None and originals[k].quality_evidence.get(KEY))
               for k in affected)
    for k in sorted(affected if has_context else ()):
        item=changes.get(k) or originals.get(k)
        if item is not None:
            changes[k]=deepcopy(item)
    peers=[changes[k] for k in sorted(affected) if k in changes] if has_context else []
    if invalidate:
        for r in peers:
            clear_delivery(r)
    else:
        reconcile_delivery(peers)
    # Refresh only aggregate metadata (not ranking) for the current run.
    summary=next((r for r in records if "delivery_summary_v9" in r.quality_evidence),None)
    if summary is not None:
        key=_key(summary)
        item=deepcopy(changes.get(key) or summary)
        data=deepcopy(item.quality_evidence.get("delivery_summary_v9")
                      or summary.quality_evidence["delivery_summary_v9"])
        data.update(final_keep=sum(disposition(changes.get(_key(r),r))=="keep" for r in records),
                    reason="MANUAL_OR_CONTEXT_EDIT")
        if data.get("selector_version") in (2,3,4):
            data["active_drops"]=sum(policy_disposition(x.status,x.decision,x.quality_evidence)[1]=="SHOOT_CONTEXT_REDUNDANT"
                                      for r in records if (x:=changes.get(_key(r),r)).quality_evidence.get("policy_result"))
        item.quality_evidence["delivery_summary_v9"]=data
        changes[key]=item
    return list(changes.values())
