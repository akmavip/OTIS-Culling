"""R3 observed roster, distinct from physical liveness.

Never derive real-person count from detector count, nor propagate liveness
through a face match. Material unresolved regions forbid replacement.
"""
from __future__ import annotations

from dataclasses import dataclass

from .delivery_roster import match_faces
from .face_identity import valid_box


@dataclass(frozen=True)
class SubjectView:
    asset_id: str
    observed_faces: tuple
    intended_ids: tuple
    unresolved: tuple
    physical_types: tuple
    support_ids: tuple
    count_state: str

    @property
    def complete(self):
        return bool(self.intended_ids) and not self.unresolved


@dataclass(frozen=True)
class SubjectProof:
    state: str = "UNKNOWN"
    matched_ids: tuple = ()
    count_state: str = "UNKNOWN"
    physical_route: str = "UNKNOWN"
    witnesses: tuple = ()
    reason: str = "UNMEASURED"


def subject_view(row, physical=None):
    q=row.quality_evidence
    faces=row.face_evidence.get("face_observations",())
    bodies=q.get("variant_observation",{}).get("people",())
    roles=q.get("subject_roles_v5",{})
    intended=set(q.get("subject_context",{}).get("face_ids",()))
    # Manual subject choices have already been resolved into subject_context.
    # Do not treat an arbitrary saved label as verified physical evidence.
    observed=[]
    supported=[]
    unresolved=[]
    physical_types=[]
    links={}
    if len(faces)!=row.face_count:
        unresolved.append("FACE_COUNT_UNRESOLVED")
    for i,body in enumerate(bodies):
        idx=body.get("face_index")
        if (type(idx) is not int or not 0<=idx<len(faces)
                or not valid_box(body.get("region"))):
            unresolved.append(f"body-{i}")
            continue
        fid=faces[idx].get("face_id")
        if not isinstance(fid,str) or not fid or fid in links:
            unresolved.append(f"body-{i}")
            continue
        links[fid]=i
    for i,face in enumerate(faces):
        fid=face.get("face_id")
        if (not isinstance(fid,str) or not fid or fid in observed
                or face.get("validity")!="VALID" or not valid_box(face.get("face_region"))):
            unresolved.append(f"face-{i}-UNRESOLVED")
            continue
        observed.append(fid)
        role=roles.get(fid,{})
        proof=(physical or {}).get(fid)
        ptype=proof.physical_type if proof is not None and proof.verified else "UNKNOWN"
        physical_types.append((fid,ptype))
        # Known static/mixed and unresolved background competitors are protected.
        if ptype in {"PICTURED","STATUE","OBJECT"} or face.get("significance")=="PICTURED":
            unresolved.append(fid+"-STATIC")
            continue
        high=(role.get("role") in {"PRIMARY","SECONDARY"}
              and role.get("confidence")=="HIGH")
        signals=set(role.get("supporting_signals",()))
        body_supported=(fid in links and high and bool(signals&{
            "BODY_HEAD_LINK","STANDING_ROW","MANUAL_SUBJECT","MANUAL_PINNED",
            "MANUAL_BODY_SUBJECT","MANUAL_BODY_PINNED"}))
        closeup_supported=(not bodies and fid in intended and high)
        if body_supported or closeup_supported:
            supported.append(fid)
        elif role.get("role")!="BACKGROUND":
            unresolved.append(fid+"-ROLE_UNRESOLVED")
    intended.update(supported)
    # All observed competitors remain in the mutual matching matrix. A
    # background face can never silently become an intended participant.
    if intended-set(supported):
        unresolved.append("INTENDED_UNSUPPORTED")
    if not intended or not observed:
        unresolved.append("NO_POSITIVE_SUBJECT_ROSTER")
    count_state="OBSERVED" if intended and not unresolved else "UNKNOWN"
    if count_state=="OBSERVED" and all(dict(physical_types).get(fid)=="LIVE_PERSON" for fid in intended):
        count_state="VERIFIED"
    return SubjectView(row.asset.asset_id,tuple(sorted(observed)),tuple(sorted(intended)),
                       tuple(sorted(set(unresolved))),tuple(sorted(physical_types)),
                       tuple(sorted(supported)),count_state)


def compare_subject(left,right,av,bv):
    ids=(left.asset_id,right.asset_id)
    if not left.observed_faces or not right.observed_faces:
        return SubjectProof(witnesses=ids,reason="OBSERVED_ROSTER_MISSING")
    pairs=match_faces(left.observed_faces,right.observed_faces,av,bv)
    if pairs is None:
        return SubjectProof(witnesses=ids,reason="COMPETITOR_VECTOR_MISSING")
    matched=tuple(sorted(pairs.items()))
    a,b=set(left.intended_ids),set(right.intended_ids)
    if not left.complete or not right.complete:
        return SubjectProof("PARTIAL" if matched else "UNKNOWN",matched,
                            witnesses=ids,reason="MATERIAL_REGION_UNRESOLVED")
    if (set(pairs)!=set(left.observed_faces) or set(pairs.values())!=set(right.observed_faces)
            or set(pairs.get(fid) for fid in a)!=b):
        # Count mismatch and an ambiguous/nonmatching descriptor are not
        # independently verified evidence that a physical person changed.
        return SubjectProof("UNKNOWN",matched,witnesses=ids,reason="MUTUAL_ROSTER_INCOMPLETE")
    verified=left.count_state==right.count_state=="VERIFIED"
    return SubjectProof("COMPLETE_VERIFIED" if verified else "COMPLETE_OBSERVED",matched,
                        "VERIFIED" if verified else "OBSERVED",
                        "LIVE" if verified else "UNKNOWN",ids,"DIRECT_MUTUAL_ROSTER")
