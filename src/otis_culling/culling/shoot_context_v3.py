"""R3 bounded contexts. A pending member never becomes an anchor or replacement."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

from .shoot_background_v3 import SAME, DIFFERENT
from .shoot_evidence_v2 import _check


def _id(row):
    return row.asset.asset_id


def _context_id(prefix, parent, rows):
    return prefix+"-"+sha256("\0".join((parent,*map(_id,rows))).encode()).hexdigest()[:24]


@dataclass(frozen=True)
class BackgroundContext:
    context_id: str
    member_ids: tuple
    confirmed_ids: tuple
    pending_ids: tuple
    anchor_ids: tuple
    boundary_reasons: tuple


@dataclass(frozen=True)
class SubjectGroup:
    group_id: str
    background_id: str
    confirmed_ids: tuple
    pending_ids: tuple
    anchor_ids: tuple
    cap_key: str


def _transition(evidence,stage,anchors,candidate,state,reason,lookahead=(),background_id=None):
    emit=getattr(evidence,"transition",None)
    if emit is not None:
        emit(stage,tuple(map(_id,anchors)),_id(candidate),state,reason,
             tuple(map(_id,lookahead)),background_id)


def _probe(anchors,row,compare,positive,different,cached=None,hint=None):
    """Root first; a previously measured conflict vetoes any positive.
    Reuse fixed anchors; do not spend native work proving every positive twice.
    """
    known=[cached(a,row) for a in anchors] if cached else []
    if any(p is not None and p.state==different for p in known):
        return different,None
    root=compare(anchors[0],row)
    if root.state in positive or root.state==different:
        return root.state,root
    if any(p is not None and p.state in positive for p in known):
        return next(p.state for p in known if p is not None and p.state in positive),root
    rest=anchors[1:]
    if hint:
        rest=sorted(rest,key=lambda a:hint(a,row),reverse=True)
    for anchor in rest:
        proof=compare(anchor,row)
        if proof.state in positive or proof.state==different:
            return proof.state,root
    return "UNKNOWN",root


def build_background_contexts(episode,evidence,options=None,cancel=None):
    """Partition the unchanged episode using fixed, directly linked anchors."""
    episode=list(episode)
    parent=_context_id("episode","r3",episode)
    cursor=0
    while cursor<len(episode):
        _check(cancel)
        root=episode[cursor]
        confirmed=[root]
        pending=[]
        anchors=[root]
        members=[root]
        reasons=[]
        cursor+=1

        def probe(candidate):
            return _probe(anchors,candidate,evidence.background_pair,{SAME},DIFFERENT,
                          getattr(evidence,"cached_background_pair",None),
                          getattr(evidence,"visual_hint",None))

        while cursor<len(episode):
            _check(cancel)
            row=episode[cursor]
            state,root_proof=probe(row)
            if state==DIFFERENT:
                reasons.append("DIRECT_DIFFERENT")
                _transition(evidence,"BACKGROUND",anchors,row,"SPLIT","DIRECT_DIFFERENT")
                break
            if state==SAME:
                _transition(evidence,"BACKGROUND",anchors,row,"ACCEPT","DIRECT_ANCHOR")
                confirmed.append(row)
                members.append(row)
                if len(anchors)<3 and root_proof is not None and root_proof.state==SAME:
                    anchors.append(row)
                cursor+=1
                continue
            # Only a later direct anchor confirmation can bridge unknown rows.
            found=None
            checked=[]
            for j in range(cursor+1,min(cursor+3,len(episode))):
                _check(cancel)
                checked.append(episode[j])
                result,later=probe(episode[j])
                if result==DIFFERENT:
                    break
                if result==SAME:
                    found=(j,later)
                    break
            if found is None:
                reasons.append("UNRESOLVED_BOUNDARY")
                _transition(evidence,"BACKGROUND",anchors,row,"SPLIT","UNRESOLVED_BOUNDARY",checked)
                break
            j,later=found
            _transition(evidence,"BACKGROUND",anchors,row,"PENDING","LOOKAHEAD_DIRECT",checked)
            pending.extend(episode[cursor:j])
            members.extend(episode[cursor:j+1])
            confirmed.append(episode[j])
            if len(anchors)<3 and later is not None and later.state==SAME:
                anchors.append(episode[j])
            reasons.append("LOOKAHEAD_PENDING")
            cursor=j+1
        yield BackgroundContext(_context_id("background",parent,members),
                                tuple(map(_id,members)),tuple(map(_id,confirmed)),
                                tuple(map(_id,pending)),tuple(map(_id,anchors)),tuple(reasons))


_COMPLETE={"COMPLETE_OBSERVED","COMPLETE_VERIFIED"}


def build_subject_groups(background,rows,evidence,cancel=None):
    """Direct fixed roster anchors and bounded pending lookahead.
    Pending rows can describe continuity but never authorize a cap/drop.
    """
    by_id={_id(r):r for r in rows}
    groups=[]
    ordered=[by_id[k] for k in background.member_ids]
    pending_bg=set(background.pending_ids)
    active=None

    def probe(group,row):
        return _probe(group["anchors"],row,evidence.subject_pair,_COMPLETE,"DIFFERENT",
                      getattr(evidence,"cached_subject_pair",None))

    def new_pending(row,reason):
        groups.append(dict(confirmed=[],pending=[row],anchors=[],cap=""))
        _transition(evidence,"SUBJECT",(),row,"PENDING",reason,background_id=background.context_id)

    for i,row in enumerate(ordered):
        _check(cancel)
        aid=_id(row)
        if aid in pending_bg:
            new_pending(row,"BACKGROUND_PENDING")
            continue
        view=evidence.subject_view(row)
        chosen=None
        conflict=False
        if view.complete:
            # Active plus at most two previous confirmed groups; pair budget
            # is shared with background/content. Never union by transitivity.
            candidates=list(reversed([g for g in groups if g["anchors"]][-3:]))
            if active is not None:
                candidates=[active]+[g for g in candidates if g is not active]
                candidates=candidates[:3]
            for group in candidates:
                state,root_proof=probe(group,row)
                if group is active and state=="DIFFERENT":
                    conflict=True
                if state in _COMPLETE:
                    chosen=group
                    _transition(evidence,"SUBJECT",group["anchors"],row,"ACCEPT","DIRECT_ROSTER",
                                background_id=background.context_id)
                    group["confirmed"].append(row)
                    if len(group["anchors"])<3 and root_proof is not None and root_proof.state in _COMPLETE:
                        group["anchors"].append(row)
                    break
        if chosen is None and active is not None and not conflict:
            # Unknown middle must have at least direct partial subject
            # support and a confirmed later anchor. No clothing-only guess.
            first=evidence.subject_pair(active["anchors"][0],row)
            if first.state=="PARTIAL" or (view.complete and first.state=="UNKNOWN"):
                checked=[]
                for later in ordered[i+1:i+3]:
                    _check(cancel)
                    if _id(later) in pending_bg:
                        break
                    checked.append(later)
                    if not evidence.subject_view(later).complete:
                        continue
                    state,_=probe(active,later)
                    if state=="DIFFERENT":
                        break
                    if state in _COMPLETE:
                        active["pending"].append(row)
                        _transition(evidence,"SUBJECT",active["anchors"],row,"PENDING",
                                    "LOOKAHEAD_DIRECT",checked,background.context_id)
                        chosen=active
                        break
        if chosen is None:
            if not view.complete:
                new_pending(row,"MATERIAL_REGION_UNRESOLVED")
                continue
            count=len(view.intended_ids)
            cap="solo_cap" if count==1 else "duo_cap" if count==2 else "group_cap"
            chosen=dict(confirmed=[row],pending=[],anchors=[row],cap=cap)
            groups.append(chosen)
            _transition(evidence,"SUBJECT",(),row,"NEW_GROUP","NO_DIRECT_ROSTER",
                        background_id=background.context_id)
        active=chosen
    for group in groups:
        members=group["confirmed"]+group["pending"]
        yield SubjectGroup(_context_id("subject",background.context_id,members),
                           background.context_id,tuple(map(_id,group["confirmed"])),
                           tuple(map(_id,group["pending"])),tuple(map(_id,group["anchors"])),group["cap"])
