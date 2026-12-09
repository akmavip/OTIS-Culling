"""R3 layered evidence, editorial selection and direct final replacement."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
import json
from math import isfinite
from time import perf_counter

import cv2
import numpy as np

from ..core import disposition
from ..diagnostics import timing
from ..models.shoot_subject_v3 import SubjectProof, compare_subject, subject_view
from ..otis_profiles import shoot_options
from ..workflows.reclassification_evidence import source_matches_saved
from .shoot_background_v3 import BackgroundCache, BackgroundProof, EpisodeBudget, SAME, compare_background
from .shoot_context_v3 import build_background_contexts, build_subject_groups, _context_id
from .shoot_evidence_v2 import _check, _linked, _live_proofs, BackgroundEvidence
from .shoot_selector_v2 import Drop, SelectionPlan, _base, _valid, _legacy, independent_keep, MAX_DEPS, REASON
from .shoot_timeline_v2 import build_time_episodes
from .variants import family_digest, _vector_distance

COMPLETE={"COMPLETE_OBSERVED","COMPLETE_VERIFIED"}


@dataclass(frozen=True)
class EditorialProof:
    state: str = "UNKNOWN"
    reason: str = "UNMEASURED"
    content_basis: str = "UNKNOWN"
    witnesses: tuple = ()
    measurements: dict = field(default_factory=dict)


def _id(row):
    return row.asset.asset_id


class ShootEpisodeEvidenceV3:
    """One coordinator owns source checks, SFace, pair/feature ledger and trace."""
    def __init__(self,episode,settings,identity,validated_ids,should_cancel=None,trace=None):
        self.rows={_id(r):r for r in episode}
        self.settings=settings
        self.identity=identity
        self.validated=frozenset(validated_ids)
        self.cancel=should_cancel
        self.trace=trace
        self.episode_id=_context_id("episode","r3",episode)
        self.budget=EpisodeBudget(len(self.rows))
        self.background=BackgroundCache()
        self.views={}
        self.vectors={}
        self.rosters={}
        self.editorial={}
        self.sources={}
        self.stats=Counter()
        self.selection_details={}

    def _key(self,a,b):
        return tuple(sorted((_id(a),_id(b))))

    def _source(self,row):
        key=_id(row)
        if key not in self.sources:
            self.sources[key]=(key in self.validated and self.identity is not None
                and not self.identity.cached_only and source_matches_saved(row,should_cancel=self.cancel))
        return self.sources[key]

    def _eligible(self,row):
        return (_id(row) in self.validated and self.identity is not None
                and not self.identity.cached_only and _valid(row))

    def _available(self,a,b):
        return (_id(a)!=_id(b) and {_id(a),_id(b)}<=self.rows.keys()
                and self._eligible(a) and self._eligible(b))

    def cached_background_pair(self,a,b):
        return self.background.pairs.get(self._key(a,b))

    def cached_subject_pair(self,a,b):
        return self.rosters.get(self._key(a,b))

    def visual_hint(self,a,b):
        from ..models.embeddings import saved_pair
        from ..analysis import hamming_distance256
        from math import dist
        left,right=a.quality_evidence,b.quality_evidence
        same_scene=bool(left.get("burst_v3",{}).get("scene_id")) and (
            left.get("burst_v3",{}).get("scene_id")==right.get("burst_v3",{}).get("scene_id"))
        try:
            dino=saved_pair(a,b)
        except (ValueError,TypeError):
            dino=False
        h=256
        if a.phash and b.phash and len(a.phash)==len(b.phash)==32:
            h=hamming_distance256(a.phash,b.phash)
        color=1e9
        if a.color_signature and b.color_signature and len(a.color_signature)==len(b.color_signature):
            color=dist(a.color_signature,b.color_signature)
        return (bool(dino),same_scene,-h,-color)

    def transition(self,stage,anchors,candidate,state,reason,lookahead=(),background_id=None):
        if self.trace:
            self.trace.emit("CONTEXT_TRANSITION",tuple(anchors)+(candidate,),episode_id=self.episode_id,
                            stage=stage,anchor_ids=anchors,candidate_id=candidate,
                            state=state,reason=reason,lookahead_ids=lookahead,context_id=background_id)

    def _record(self,stage,key,p,**metrics):
        self.stats[stage+"_"+p.reason]+=1
        if self.trace:
            self.trace.pair_once(stage,key,directional=stage=="CONTENT_EVIDENCE",
                                 episode_id=self.episode_id,state=p.state,reason=p.reason,**metrics)

    def background_pair(self,a,b):
        _check(self.cancel)
        key=self._key(a,b)
        start=perf_counter()
        if not self._available(a,b):
            p=BackgroundProof(reason="FRESH_REQUIRED" if self.identity is not None and self.identity.cached_only
                              else "SOURCE_UNVERIFIED",witness_ids=key)
        else:
            # Geometry first on bounded thumbnails, then verify source families
            # for positive evidence. Failed geometry never incurs SFace/full SHA.
            p=compare_background(a,b,self.background,self.budget,self.cancel)
            if p.state==SAME and not (self._source(a) and self._source(b)):
                p=BackgroundProof(reason="SOURCE_UNVERIFIED",witness_ids=key)
                self.background.pairs[key]=p
        hint=self.visual_hint(a,b) if self.trace else ()
        metrics=dict(p.measurements)
        if hint:
            metrics.update(dino_support=hint[0],legacy_scene_hint=hint[1],phash_distance=-hint[2],
                           color_distance=-hint[3])
        self._record("BACKGROUND_PAIR_EVIDENCE",key,p,route=p.route,measurements=metrics,
                     elapsed_ms=round((perf_counter()-start)*1000,3))
        return p

    def subject_view(self,row):
        key=_id(row)
        if key not in self.views:
            self.views[key]=subject_view(row)
            view=self.views[key]
            if self.trace:
                self.trace.emit("ROLE_EVIDENCE",(key,),episode_id=self.episode_id,
                    observed_count=len(view.observed_faces),intended_count=len(view.intended_ids),
                    support_ids=view.support_ids,unresolved_ids=view.unresolved,
                    physical_types=view.physical_types,count_state=view.count_state,
                    reason="OBSERVED_COMPLETE" if view.complete else "MATERIAL_REGION_UNRESOLVED")
        return self.views[key]

    def _collect(self,row):
        key=_id(row)
        if key not in self.vectors:
            with timing.scoped_fields(asset_id=key):
                self.vectors[key]=(self.identity.collect(row,requested_face_ids=self.subject_view(row).observed_faces)
                                   if self._source(row) else {})
        return self.vectors[key]

    def subject_pair(self,a,b):
        _check(self.cancel)
        key=self._key(a,b)
        if key in self.rosters:
            self.stats["roster_cache_hits"]+=1
            return self.rosters[key]
        start=perf_counter()
        if not self._available(a,b) or not (self._source(a) and self._source(b)):
            p=SubjectProof(witnesses=key,reason="SOURCE_UNVERIFIED")
        elif not self.budget.admit(key):
            p=SubjectProof(witnesses=key,reason="PAIR_BUDGET")
        else:
            first,second=(self.rows[k] for k in key)
            av,bv=self._collect(first),self._collect(second)
            va,vb=self.subject_view(first),self.subject_view(second)
            p=compare_subject(va,vb,av,bv)
            bg=self.background.pairs.get(key)
            if p.state=="COMPLETE_OBSERVED" and bg is not None and bg.state==SAME:
                # This proof is only for this direct pair; no cross-row propagation.
                live=_live_proofs(first,second,dict(p.matched_ids),BackgroundEvidence(state="DIRECT"),self.settings)
                if all(live.get(k) for k in key):
                    verified=compare_subject(subject_view(first,live[key[0]]),
                                             subject_view(second,live[key[1]]),av,bv)
                    if verified.state=="COMPLETE_VERIFIED":
                        p=verified
            self.rosters[key]=p
        views=[self.subject_view(self.rows[k]) for k in key if k in self.rows]
        self._record("ROSTER_PAIR_EVIDENCE",key,p,matched_count=len(p.matched_ids),
                     observed_count=[len(v.observed_faces) for v in views],
                     intended_count=[len(v.intended_ids) for v in views],
                     unresolved_count=[len(v.unresolved) for v in views],
                     count_state=p.count_state,physical_route=p.physical_route,
                     elapsed_ms=round((perf_counter()-start)*1000,3))
        return p

    def editorial_pair(self,source,target):
        _check(self.cancel)
        key=(_id(source),_id(target))
        if key not in self.editorial:
            p=_editorial_pair(source,target,self)
            if p.reason not in {"ORB_BUDGET","PAIR_BUDGET"}:
                self.editorial[key]=p
            self._record("CONTENT_EVIDENCE",key,p,route=p.content_basis,measurements=p.measurements)
        else:
            p=self.editorial[key]
        return p


def _focus(row,view):
    faces={f.get("face_id"):f for f in row.face_evidence.get("face_observations",())}
    values=[faces.get(fid,{}).get("normalized_face_blur") for fid in view.intended_ids]
    if not values or any(type(v) not in (int,float) or not isfinite(v) or v<0 for v in values):
        return None
    return min(values)


def _editorial_pair(source,target,evidence):
    a,b=source,target
    key=(_id(a),_id(b))
    def result(reason,state="UNKNOWN",basis="UNKNOWN",measurements=None):
        return EditorialProof(state,reason,basis,key,measurements or {})
    bg=evidence.background_pair(a,b)
    if bg.state!=SAME:
        return result(bg.reason)
    roster=evidence.subject_pair(a,b)
    if roster.state not in COMPLETE:
        return result(roster.reason)
    qa,qb=a.quality_evidence,b.quality_evidence
    intents=[q.get("effective_scene_intent") for q in (qa,qb)]
    if intents[0]!=intents[1] or intents[0] not in {"NATURAL","GROUP","PORTRAIT"}:
        return result("INTENT_CONTENT_BOUNDARY","PROTECTED_DISTINCT")
    if any(r.decision.override is not None or not _valid(r)
           or r.quality_evidence.get("burst_v3",{}).get("review_conflict")
           or r.quality_evidence.get("edge_regions") or "EDGE_INTRUDER" in r.decision.issues
           for r in (a,b)):
        return result("SOURCE_OR_CONTENT_PROTECTED")
    va,vb=evidence.subject_view(a),evidence.subject_view(b)
    if _focus(a,va) is None or _focus(b,vb) is None:
        return result("QUALITY_UNCOMPARABLE")
    pairs=roster.matched_ids if _id(a)<_id(b) else tuple((y,x) for x,y in roster.matched_ids)
    intended=set(va.intended_ids)
    first,second=evidence.background.feature(a),evidence.background.feature(b)
    if first is None or second is None or not bg.transform:
        return result("CONTENT_GEOMETRY_UNAVAILABLE")
    matrix=np.asarray(bg.transform,dtype=np.float64)
    if _id(a)>_id(b):
        matrix=cv2.invertAffineTransform(matrix)
    scale=float(np.hypot(*matrix[:,0]))
    params=(evidence.settings.decision_policy or {}).get("params",{})
    if params.get("keep_wide_and_close",False) and not .83<=scale<=1.2:
        return result("KEEP_WIDE_CLOSE","PROTECTED_DISTINCT")
    measurements={"scale":scale,"focus":[_focus(a,va),_focus(b,vb)]}
    from .burst import HAND
    for x,y in pairs:
        if x not in intended:
            continue
        p,q=_linked(a,x),_linked(b,y)
        if len(p)!=1 or len(q)!=1:
            # Only two explicitly supported face-only close-ups, with a
            # directly aligned intended ROI, can replace without body pose.
            from ..models.delivery_roster import _near_box
            from ..models.face_identity import valid_box
            if (p or q or qa.get("variant_observation",{}).get("people")
                    or qb.get("variant_observation",{}).get("people")):
                return result("BODY_ACTION_UNMEASURED")
            fa={f.get("face_id"):f for f in a.face_evidence.get("face_observations",())}
            fb={f.get("face_id"):f for f in b.face_evidence.get("face_observations",())}
            la,lb=fa.get(x,{}).get("face_region"),fb.get(y,{}).get("face_region")
            if not valid_box(la) or not valid_box(lb) or min(*la[2:],*lb[2:])<.18:
                return result("CLOSEUP_ROI_UNMEASURED")
            h,w=first.preview.shape[:2]
            h2,w2=second.preview.shape[:2]
            x0,y0,bw,bh=la
            corners=np.array([[x0*w,y0*h],[(x0+bw)*w,y0*h],
                              [x0*w,(y0+bh)*h],[(x0+bw)*w,(y0+bh)*h]])
            mapped=corners@matrix[:,:2].T+matrix[:,2]
            lo,hi=mapped.min(axis=0),mapped.max(axis=0)
            projected=[float(v) for v in (lo[0]/w2,lo[1]/h2,(hi[0]-lo[0])/w2,(hi[1]-lo[1])/h2)]
            if not _near_box(projected,lb):
                return result("CLOSEUP_ROI_UNALIGNED")
            continue
        p,q=p[0],q[0]
        distances={j:_vector_distance(p.get("pose",{}).get(j),q.get("pose",{}).get(j))
                   for j in ("11","12","13","14","15","16","23","24")}
        measurements["action"]=max(measurements.get("action",0),max((v for v in distances.values() if v is not None),default=0))
        if any(v is not None and v>(1.15 if j in ("15","16") else .70 if j in ("23","24") else .65)
               for j,v in distances.items()):
            return result("ACTION_BOUNDARY","PROTECTED_DISTINCT",measurements=measurements)
        if any(distances[j] is None for j in ("11","12")) or not any(
                distances[j] is not None for j in ("15","16","23","24")):
            return result("INSUFFICIENT_ACTION_SUPPORT")
        for side in ("left","right"):
            ha,hb=((body.get("hands") or {}).get(side) for body in (p,q))
            if bool(ha)!=bool(hb):
                return result("HAND_UNRESOLVED")
            if ha and hb:
                distance=_vector_distance(ha.get("shape"),hb.get("shape"))
                if distance is None:
                    return result("HAND_UNRESOLVED")
                measurements["hand"]=max(measurements.get("hand",0),distance)
                if distance>HAND[1]:
                    return result("HAND_ACTION_BOUNDARY","PROTECTED_DISTINCT",measurements=measurements)
    # Directional lost source content: missing subject or textured region
    # cannot be licensed by a background overlap. Low-detail border only.
    reverse=cv2.invertAffineTransform(matrix)
    size=first.preview.shape[1],first.preview.shape[0]
    support=cv2.warpAffine(np.ones(second.mask.shape,np.float32),reverse,size)>=1.-1e-6
    lost=~support
    measurements["crop"]=float(lost.mean())
    if lost.any():
        if (lost & (first.mask==0)).any():
            return result("SOURCE_SUBJECT_CROP","PROTECTED_DISTINCT")
        h,w=lost.shape
        small=(round(200*w/max(h,w)),round(200*h/max(h,w)))
        gray=cv2.resize(cv2.cvtColor(first.preview,cv2.COLOR_RGB2GRAY),small,interpolation=cv2.INTER_AREA)
        missing=cv2.resize(lost.astype(np.float32),small,interpolation=cv2.INTER_AREA)>0
        for y in range(0,gray.shape[0],20):
            for x in range(0,gray.shape[1],20):
                tile=gray[y:y+20,x:x+20]
                if missing[y:y+20,x:x+20].any() and tile.std()>=7:
                    return result("SOURCE_TEXTURE_CROP","PROTECTED_DISTINCT")
    directions=bg.measurements.get("directions",())
    if len(directions)!=2 or any(not v.get("agreement") or v["agreement"].get("unexplained")
                                 for v in directions):
        return result("UNEXPLAINED_LOCAL_CONTENT")
    # V1 is an optional corroboration route, not permission to bypass vetoes.
    from .delivery_context import _visual, _pose_relation
    from ..models.delivery_roster import complete_match
    ra,rb=qa.get("delivery_roster_v9"),qb.get("delivery_roster_v9")
    v1=False
    if ra and rb and complete_match(ra,rb,evidence._collect(a),evidence._collect(b)) is not None:
        v1=_visual(a,b) and _pose_relation(a,b,dict(pairs)) in {"MINOR","MAJOR"}
    return result("DIRECT_EDITORIAL_ALTERNATIVE","ALTERNATIVE",
                  "V1_SUPPORTED" if v1 else "LOCALIZED_EDITORIAL",measurements)


def evidence_signature_v3(row):
    q=row.quality_evidence
    # UI history restores no analysis PNG and refreshes display names. Source
    # family SHA binds original pixels; signatures use durable semantic fields.
    relation={k:v for k,v in q.get("burst_v3",{}).items()
              if k not in {"display_name","peer_name","representative_name","replacement_name"}}
    data=(family_digest(row),_valid(row),_legacy(row),q.get("subject_policy",{}),
          q.get("effective_scene_intent"),q.get("subject_context",{}),
          q.get("subject_roles_v5",{}),q.get("variant_observation",{}),
          q.get("edge_regions",()),relation,q.get("policy_result",{}).get("action"),
          q.get("policy_result",{}).get("winning"),q.get("policy_result",{}).get("profile",{}),
          row.face_evidence.get("face_observations",()),row.phash.hex() if row.phash else None,
          row.color_signature,sorted(row.decision.issues),
          q.get("group_embedding_profile",[]),q.get("group_embedding",{}))
    return sha256(json.dumps(data,sort_keys=True,default=str).encode()).hexdigest()


def rank_editorial(candidates,evidence):
    """Compare measured intended-subject focus and only mutually known metrics."""
    from ..models.expression import group_expression
    signals={}
    for row in candidates:
        view=evidence.subject_view(row)
        focus=_focus(row,view)
        if focus is None or not view.complete:
            continue
        faces=[f for f in row.face_evidence.get("face_observations",()) if f.get("face_id") in view.intended_ids]
        closed=sum(f.get("eye_status")=="CLOSED" and not f.get("posed_closed") for f in faces) if all(
            f.get("eye_status") in {"OPEN","CLOSED"} for f in faces) else None
        visibility=[f.get("visibility",{}).get(k) for f in faces for k in ("left_eye","right_eye","mouth")]
        covered=sum(v!="CLEAR" for v in visibility) if all(v in {"CLEAR","UNCERTAIN"} for v in visibility) else None
        expression=group_expression(faces) if covered==0 else None
        if type(expression) not in (int,float) or not isfinite(expression):
            expression=None
        facing=sum(f.get("head_direction")=="FRONT" and f.get("eye_gaze")=="CAMERA" for f in faces)
        intent=row.quality_evidence.get("effective_scene_intent")
        signals[_id(row)]=(focus,closed,covered,expression,facing if intent in {"GROUP","PORTRAIT"} else None)
    if not signals:
        return ()
    best=max(s[0] for s in signals.values())
    comparable={i:all(s[i] is not None for s in signals.values()) for i in range(1,5)}
    def rank(aid):
        s=signals[aid]
        return (s[1] if comparable[1] else 0,s[2] if comparable[2] else 0,
                s[0]<.85*best,-s[4] if comparable[4] else 0,
                -s[3] if comparable[3] else 0,-s[0],aid)
    return tuple(sorted(signals,key=rank))


def build_content_units(group,rows,evidence,cancel=None):
    by_id={_id(r):r for r in rows}
    units=[]
    for aid in group.confirmed_ids:
        _check(cancel)
        placed=False
        for unit in units:
            # A bounded ledger prevents this loop turning into all-pairs ORB.
            a,b=by_id[aid],by_id[unit[0]]
            if evidence.editorial_pair(a,b).state=="ALTERNATIVE" and evidence.editorial_pair(b,a).state=="ALTERNATIVE":
                unit.append(aid)
                placed=True
                break
            if len(evidence.budget.pairs)>=evidence.budget.pair_limit:
                break
        if not placed:
            units.append([aid])
    return tuple(tuple(u) for u in units)


def select_editorial(group,rows,evidence,settings,options,legacy_sets,cancel=None):
    by_id={_id(r):r for r in rows if _id(r) in group.confirmed_ids}
    keeps={k:r for k,r in by_id.items() if _base(r)[0]=="keep"}
    ranked=rank_editorial(list(keeps.values()),evidence)
    protected={k for k,r in keeps.items() if k not in ranked or r.decision.override is not None or not _valid(r)}
    selected=set(protected)
    for k in keeps:
        evidence.selection_details[k]={"rank":ranked.index(k)+1 if k in ranked else None,
            "rank_reason":"COMPARABLE_SUBJECT_QUALITY" if k in ranked else "RANK_UNCOMPARABLE"}
        if k in protected:
            evidence.selection_details[k]["hold_reason"]="MANUAL_OR_UNMEASURED_RANK"
    units=build_content_units(group,rows,evidence,cancel)
    unit_by_id={k:i for i,u in enumerate(units) for k in u}
    for unit in units:
        available=[k for k in ranked if k in unit and independent_keep(keeps[k])
                   and keeps[k].decision.override is None]
        if available:
            selected.add(available[0])
        else:
            selected.update(k for k in unit if k in keeps)
    for k in ranked:
        if len(selected)>=options[group.cap_key]:
            break
        if independent_keep(keeps[k]):
            selected.add(k)

    def proof(k,target):
        row,peer=keeps[k],keeps[target]
        def hold(reason):
            evidence.selection_details[k]["hold_reason"]=reason
            return None
        if unit_by_id.get(k)!=unit_by_id.get(target):
            return hold("DIFFERENT_CONTENT_UNIT")
        if not independent_keep(peer) or peer.decision.override is not None:
            return hold("PEER_NOT_INDEPENDENT_KEEP")
        direct=evidence.editorial_pair(row,peer)
        if direct.state!="ALTERNATIVE":
            return hold(direct.reason)
        witnesses=set(direct.witnesses)|{k,target}
        sid,rep=_legacy(row)
        spares=[]
        if sid:
            members=legacy_sets.get(sid,())
            if len(members)>MAX_DEPS or any(_id(r) not in by_id for r in members):
                return hold("LEGACY_SET_OUTSIDE_CONFIRMED_GROUP")
            for spare in members:
                spid=_id(spare)
                if spid==k or _legacy(spare)[1]!=k:
                    continue
                if (not _valid(spare) or spare.decision.override is not None
                        or _base(spare)[1] not in {"CONFIRMED_DUPLICATE","SAME_MOMENT"}
                        or unit_by_id.get(spid)!=unit_by_id.get(k)):
                    return hold("SPARE_NOT_REPLACEABLE")
                p=evidence.editorial_pair(spare,peer)
                if p.state!="ALTERNATIVE":
                    return hold("SPARE_"+p.reason)
                witnesses.update(p.witnesses)
                spares.append(spid)
        fallback=_base(row)[1]=="LESS_REVIEW_BEST_AVAILABLE"
        if fallback and (not sid or rep!=k or not spares):
            return hold("FALLBACK_WITHOUT_CLOSURE")
        if len(witnesses)>MAX_DEPS or not witnesses<=by_id.keys():
            return hold("WITNESS_BOUNDARY")
        return Drop(k,target,tuple(sorted(witnesses)),tuple(sorted(spares)),fallback)

    drops=[]
    for k in ranked:
        _check(cancel)
        if k in selected:
            continue
        found=None
        for peer in ranked:
            if peer in selected:
                found=proof(k,peer)
                if found:
                    break
        if found:
            evidence.selection_details[k].pop("hold_reason",None)
            drops.append(found)
        else:
            selected.add(k)
            protected.add(k)
    plan=SelectionPlan(tuple(sorted(selected)),tuple(drops),tuple(sorted(protected)),
                       tuple(sorted({w for d in drops for w in d.witnesses})),
                       tuple((s,d.target_id) for d in drops for s in d.spare_ids))
    return plan,units


def _metadata(group,plan,units,by_id,options,evidence):
    data={}
    unit_by_id={k:f"{group.group_id}-{i}" for i,u in enumerate(units) for k in u}
    for k in group.confirmed_ids:
        row=by_id[k]
        sid,rep=_legacy(row)
        data[k]=dict(version=2,selector_version=3,context_id=group.group_id,
                     background_id=group.background_id,content_unit_id=unit_by_id[k],
                     cap=options[group.cap_key],legacy_set_id=sid,legacy_rep_id=rep,
                     evidence_signature=evidence_signature_v3(row),suspended=False)
    for drop in plan.drops:
        target=by_id[drop.target_id]
        roster=evidence.subject_pair(by_id[drop.asset_id],target)
        direct=evidence.editorial_pair(by_id[drop.asset_id],target)
        proof=dict(version=2,background=SAME,subject=roster.state,content="ALTERNATIVE",
                   replacement="SAFE",physical_route=roster.physical_route,count_state=roster.count_state,
                   content_basis=direct.content_basis,witness_ids=list(drop.witnesses),
                   signatures={k:evidence_signature_v3(by_id[k]) for k in drop.witnesses},
                   spare_ids=list(drop.spare_ids),fallback_verified=drop.fallback)
        data[drop.asset_id].update(reason=REASON,replacement_asset_id=drop.target_id,
                                  replacement_name=target.asset.path.name,proof=proof)
        for k in drop.spare_ids:
            data[k].update(legacy_representative_id=drop.asset_id,
                           replacement_asset_id=drop.target_id,replacement_name=target.asset.path.name)
    return data


def apply_shoot_selector_v3(records,settings,identity=None,should_cancel=None,trace=None,*,strategy=None):
    """Stage all direct proof before publishing; never mutate older raw observations."""
    from .delivery_context import _sync,clear_delivery
    options=shoot_options(settings.decision_policy)
    if not options or not options["enabled"]:
        return
    start=perf_counter()
    valid={_id(r) for r in records if _valid(r)}
    if identity is not None and identity.cached_only:
        valid.intersection_update(getattr(identity,"validated_ids",()))
    by_id={_id(r):r for r in records}
    sets=defaultdict(list)
    for row in records:
        if _legacy(row)[0]:
            sets[_legacy(row)[0]].append(row)
    baseline=sum(_base(r)[0]=="keep" for r in records)
    prepared={}
    membership={}
    stats=Counter()
    stats["timeline_valid"]=len(valid)
    stats["timeline_excluded"]=len(records)-len(valid)
    if trace:
        for row in records:
            if _id(row) not in valid:
                membership[_id(row)]={"reason":"TIMELINE_ADMISSION_HOLD"}
    for episode in build_time_episodes(records,options,valid,should_cancel):
        _check(should_cancel)
        eid=_context_id("episode","r3",episode)
        stats["episodes"]+=1
        if trace:
            for r in episode:
                membership[_id(r)]={"episode_id":eid}
        if trace:
            clocks=[(r.asset.capture_clock or {}).get("seconds") for r in episode]
            gaps=[b-a for a,b in zip(clocks,clocks[1:]) if a is not None and b is not None]
            trace.emit("EPISODE_SUMMARY",tuple(map(_id,episode)),episode_id=eid,
                       member_ids=list(map(_id,episode)),size=len(episode),singleton=len(episode)==1,
                       span_s=clocks[-1]-clocks[0] if clocks[0] is not None and clocks[-1] is not None else None,
                       max_gap_s=max(gaps,default=0))
        if len(episode)<2:
            stats["singleton_episodes"]+=1
            continue
        evidence=ShootEpisodeEvidenceV3(episode,settings,identity,valid,should_cancel,trace)
        if strategy is not None and strategy.auto and identity is not None and not identity.cached_only:
            from ..workflows.adaptive_prefetch import choose_worker_plan,hardware_budget
            plan=choose_worker_plan(hardware_budget(),450,450)
            if plan.workers>1 and plan.bytes_budget>=plan.reservation_per_item:
                evidence.background.prepare([r for r in episode if evidence._eligible(r)],
                                            plan.workers,should_cancel)
        backgrounds=list(build_background_contexts(episode,evidence,options,should_cancel))
        groups=[]
        for background in backgrounds:
            if trace:
                trace.emit("CONTEXT_SUMMARY",background.member_ids,episode_id=eid,
                           context_id=background.context_id,member_ids=background.member_ids,
                           confirmed_ids=background.confirmed_ids,pending_ids=background.pending_ids,
                           anchor_ids=background.anchor_ids)
            for group in build_subject_groups(background,episode,evidence,should_cancel):
                groups.append(group)
                if trace:
                    for k in group.confirmed_ids+group.pending_ids:
                        membership[k].update(context_id=background.context_id,group_id=group.group_id,
                                             cap=options.get(group.cap_key))
                if trace:
                    trace.emit("CONTEXT_SUMMARY",group.confirmed_ids+group.pending_ids,episode_id=eid,
                               context_id=background.context_id,group_id=group.group_id,
                               confirmed_ids=group.confirmed_ids,pending_ids=group.pending_ids,
                               anchor_ids=group.anchor_ids)
        evidence.budget.replacement=True
        for group in groups:
            stats["subject_groups"]+=1
            if len(group.confirmed_ids)<2 or not group.cap_key:
                if trace:
                    for k in group.confirmed_ids+group.pending_ids:
                        membership[k]["reason"]="UNVERIFIED_OR_SINGLE_SUBJECT_GROUP"
                continue
            plan,units=select_editorial(group,episode,evidence,settings,options,sets,should_cancel)
            if trace:
                for i,u in enumerate(units):
                    for k in u:
                        membership[k]["content_unit_id"]=f"{group.group_id}-{i}"
                        membership[k]["reason"]=("PROTECTED_OR_NO_DIRECT_REPLACEMENT" if k in plan.protected
                            else "LOCAL_SELECTED" if k in plan.survivors else "DIRECT_REPLACEMENT")
                        membership[k]["selected"]=k in plan.survivors
                        membership[k].update(evidence.selection_details.get(k,{}))
            if plan.drops:
                prepared.update(_metadata(group,plan,units,by_id,options,evidence))
                stats["selected_contexts"]+=1
        stats.update(evidence.stats)
        stats["pair_attempts"]+=len(evidence.budget.pairs)
        stats["orb_attempts"]+=len(evidence.budget.orb_pairs)
        stats["background_contexts"]+=len(backgrounds)
        stats["feature_rows"]+=len(evidence.background.features)
        stats["identity_rows"]+=len(evidence.vectors)
        stats["direct_background_pairs"]+=sum(p.state==SAME for p in evidence.background.pairs.values())
        stats["observed_roster_pairs"]+=sum(p.state=="COMPLETE_OBSERVED" for p in evidence.rosters.values())
        stats["verified_roster_pairs"]+=sum(p.state=="COMPLETE_VERIFIED" for p in evidence.rosters.values())
    invalid=set()
    for k,data in prepared.items():
        _check(should_cancel)
        if not source_matches_saved(by_id[k],should_cancel=should_cancel):
            invalid.add(data["context_id"])
    if invalid:
        prepared={k:v for k,v in prepared.items() if v["context_id"] not in invalid}
    _check(should_cancel)
    for row in records:
        clear_delivery(row)
        row.quality_evidence.pop("delivery_summary_v9",None)
        info=prepared.get(_id(row))
        if info:
            row.quality_evidence["delivery_v9"]=info
        _sync(row)
        if trace:
            proof=(info or {}).get("proof",{})
            fields=dict(membership.get(_id(row),{}))
            reason=fields.pop("reason","SINGLETON_OR_NO_AUTHORIZED_DROP")
            if info:
                reason=info.get("reason",reason)
            elif reason=="DIRECT_REPLACEMENT":
                reason="PUBLISH_SOURCE_HOLD"
            trace.emit("SELECTION_DECISION",(_id(row),),base_action=_base(row)[0],
                       final_action=disposition(row),**fields,reason=reason,
                       target_id=(info or {}).get("replacement_asset_id"),
                       witness_ids=proof.get("witness_ids",[]),spare_ids=proof.get("spare_ids",[]),
                       status="PUBLISHED" if info else "BASE")
    final=sum(disposition(r)=="keep" for r in records)
    summary=dict(version=2,selector_version=3,selector_revision="R3",denominator=len(by_id),
                 baseline_keep=baseline,final_keep=final,automatic_drops=baseline-final,
                 active_drops=baseline-final,selected_contexts=len({d["context_id"] for d in prepared.values()}),
                 target_min=25,target_max=30,counters=dict(stats),elapsed_ms=round((perf_counter()-start)*1000,3))
    timing.mark("SHOOT_SELECTOR_SUMMARY",**summary)
    if records:
        min(records,key=_id).quality_evidence["delivery_summary_v9"]=summary


def reconcile_shoot_v3(records):
    """Suspend invalid direct proof without rerank/inference; exact undo can restore."""
    from ..core import valid_delivery_proof_v3, _r3_delivery_profile
    from .delivery_context import _sync
    by_id={_id(r):r for r in records}
    data={k:r.quality_evidence.get("delivery_v9",{}) for k,r in by_id.items()}
    for k,row in by_id.items():
        info=data[k]
        if info.get("selector_version")!=3 or info.get("reason")!=REASON:
            continue
        target_id=info.get("replacement_asset_id")
        if not valid_delivery_proof_v3(k,info,_base(row)[1]):
            info["suspended"]=True
            continue
        p=info["proof"]
        witnesses=p["witness_ids"]
        sigs=p["signatures"]
        spares=p["spare_ids"]
        target=by_id.get(target_id)
        peer=data.get(target_id,{})
        valid=(target is not None and _valid(row) and row.decision.override is None
               and _r3_delivery_profile(row.quality_evidence.get("policy_result",{}).get("profile",{}))
               and _r3_delivery_profile(target.quality_evidence.get("policy_result",{}).get("profile",{}))
               and _base(row)[0]=="keep" and independent_keep(target)
               and target.decision.override is None
               and peer.get("version")==2 and peer.get("selector_version")==3
               and not peer.get("reason") and peer.get("context_id")==info.get("context_id")
               and peer.get("background_id")==info.get("background_id")
               and peer.get("content_unit_id")==info.get("content_unit_id")
               and info.get("evidence_signature")==evidence_signature_v3(row)
               and peer.get("evidence_signature")==evidence_signature_v3(target)
               and all(w in by_id and _valid(by_id[w]) and by_id[w].decision.override is None
                       and sigs[w]==evidence_signature_v3(by_id[w]) for w in witnesses)
               and all(_base(by_id[s])[1] in {"CONFIRMED_DUPLICATE","SAME_MOMENT"}
                       and _legacy(by_id[s])[1]==k
                       and data[s].get("legacy_representative_id")==k
                       and data[s].get("replacement_asset_id")==target_id
                       and data[s].get("context_id")==info.get("context_id")
                       and data[s].get("content_unit_id")==info.get("content_unit_id") for s in spares))
        info["suspended"]=not valid
    for k,row in by_id.items():
        info=data[k]
        if info.get("selector_version")!=3:
            continue
        original=info.get("legacy_representative_id")
        if isinstance(original,str) and original:
            rep=data.get(original,{})
            target_id=info.get("replacement_asset_id")
            target=by_id.get(target_id) if isinstance(target_id,str) else None
            proof=rep.get("proof")
            info["suspended"]=not (rep.get("reason")==REASON and rep.get("suspended") is False
                and isinstance(proof,dict) and isinstance(proof.get("spare_ids"),(list,tuple))
                and k in proof["spare_ids"]
                and rep.get("replacement_asset_id")==target_id and target is not None
                and disposition(target)=="keep" and row.decision.override is None
                and _legacy(row)[1]==original and info.get("evidence_signature")==evidence_signature_v3(row))
        _sync(row)
