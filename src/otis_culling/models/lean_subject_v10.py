"""V10 observed roster: identity, physical type and role remain separate."""
from dataclasses import dataclass
from math import isfinite
from .face_identity import valid_box
from .delivery_roster import match_faces
from .shoot_subject_v3 import SubjectProof


@dataclass(frozen=True)
class ObservedView:
    asset_id: str
    observed_faces: tuple
    intended_ids: tuple
    unresolved: tuple
    nonprimary: tuple
    physical_types: tuple
    static: bool=False

    @property
    def complete(self):
        return not self.unresolved and (bool(self.intended_ids) or self.static)


def _center_in_face_body(face,body):
    x,y,w,h=face
    bx,by,bw,bh=body
    return bx<=x+w/2<=bx+bw and by-.15*bh<=y+h/2<=by+.55*bh


def observed_view(row):
    q=row.quality_evidence
    faces=row.face_evidence.get("face_observations",())
    bodies=q.get("variant_observation",{}).get("people",())
    roles=q.get("subject_roles_v5",{})
    chosen=set(q.get("subject_context",{}).get("face_ids",()))
    observed={};intended=set();unknown=[];nonprimary=[];physical=[]
    for i,f in enumerate(faces):
        fid=f.get("face_id"); box=f.get("face_region")
        if not isinstance(fid,str) or fid in observed or not valid_box(box):
            unknown.append(f"FACE_{i}_REGION_UNKNOWN")
            continue
        role=roles.get(fid,{})
        physical_type=("STATIC_OR_PRINT" if f.get("significance")=="PICTURED"
                       or role.get("physical_type") in {"PICTURED","STATUE","OBJECT","REFLECTION","MIRROR"} else "UNKNOWN")
        physical.append((fid,physical_type))
        if f.get("validity")!="VALID":
            # Only a positively aligned background ROI may later be tolerated.
            if fid not in chosen and role.get("role")=="BACKGROUND":
                nonprimary.append(fid)
            else:unknown.append(fid)
            continue
        observed[fid]=box
        intended_role=(role.get("role") in {"PRIMARY","SECONDARY"}
                       and role.get("confidence") in {"HIGH","MEDIUM"})
        if physical_type!="UNKNOWN" and (fid in chosen or intended_role):
            unknown.append(fid)
        elif fid in chosen or intended_role:
            intended.add(fid)
        else:
            nonprimary.append(fid)
    if chosen-intended:
        unknown.extend(sorted(chosen-intended))
    # A face can establish an observed participant without a measured body.
    # Conversely, an unlinked body cannot be silently counted as that face.
    linked=set()
    for i,body in enumerate(bodies):
        box=body.get("region"); role=roles.get(f"body-{i}",{})
        if not valid_box(box):
            unknown.append(f"body-{i}")
            continue
        idx=body.get("face_index")
        fid=faces[idx].get("face_id") if type(idx) is int and 0<=idx<len(faces) else None
        if fid not in observed or not _center_in_face_body(observed[fid],box):
            matches=[k for k,v in observed.items() if _center_in_face_body(v,box)]
            fid=matches[0] if len(matches)==1 else None
        if fid is None or fid in linked:
            unknown.append(f"body-{i}")
        else:
            linked.add(fid)
    if len(faces)!=row.face_count:
        unknown.append("FACE_COUNT_UNRESOLVED")
    static=(not faces and not bodies and row.face_count==0 and row.eye_status=="NO_FACE"
            and q.get("variant_observation",{}).get("status")=="MEASURED")
    if not intended and not static:
        unknown.append("NO_INTENDED_SUBJECT")
    return ObservedView(row.asset.asset_id,tuple(sorted(observed)),tuple(sorted(intended)),
                        tuple(sorted(set(unknown))),tuple(sorted(set(nonprimary))),
                        tuple(sorted(physical)),static)


def compare_observed(left,right,av,bv,*,same_nonmaterial=None):
    ids=(left.asset_id,right.asset_id)
    if left.static and right.static and left.complete and right.complete:
        return SubjectProof("STATIC_OBSERVED",(),"OBSERVED_STATIC","UNKNOWN",ids,"NO_PERSON_OBSERVED")
    if not left.complete or not right.complete or left.static or right.static:
        return SubjectProof(witnesses=ids,reason="MATERIAL_REGION_UNRESOLVED")
    # Preserve competition among all available observed faces. Absence of a
    # vector on a material face is never counted as a positive identity.
    a=tuple(k for k in left.observed_faces if k in av)
    b=tuple(k for k in right.observed_faces if k in bv)
    pairs=match_faces(a,b,av,bv)
    if not pairs:
        return SubjectProof(witnesses=ids,reason="COMPETITOR_VECTOR_MISSING")
    intended_a,intended_b=set(left.intended_ids),set(right.intended_ids)
    if not intended_a<=pairs.keys() or {pairs[k] for k in intended_a}!=intended_b:
        return SubjectProof("PARTIAL",tuple(sorted(pairs.items())),witnesses=ids,reason="INTENDED_ROSTER_MISMATCH")
    # Additional observed/printed/background faces must either match or have
    # direct photometric nonmaterial evidence on the opposite frame.
    for v,matched,side in ((left,set(pairs),0),(right,set(pairs.values()),1)):
        for fid in (set(v.observed_faces)|set(v.nonprimary))-matched:
            if fid not in v.nonprimary or same_nonmaterial is None or not same_nonmaterial(side,fid):
                return SubjectProof("PARTIAL",tuple(sorted(pairs.items())),witnesses=ids,reason="UNRESOLVED_COMPETITOR")
    # Even a matching embedding is not proof that a reflection/print is
    # interchangeable. Resolve physical disagreement and competing regions.
    types_a,types_b=dict(left.physical_types),dict(right.physical_types)
    for x,y in pairs.items():
        if types_a.get(x)!=types_b.get(y):
            return SubjectProof("PARTIAL",tuple(sorted(pairs.items())),witnesses=ids,reason="PHYSICAL_TYPE_CONFLICT")
        if x in left.nonprimary or y in right.nonprimary:
            if same_nonmaterial is None or not same_nonmaterial(0,x) or not same_nonmaterial(1,y):
                return SubjectProof("PARTIAL",tuple(sorted(pairs.items())),witnesses=ids,reason="COMPETING_REGION_UNRESOLVED")
    # No physical liveness assertion.
    return SubjectProof("COMPLETE_OBSERVED",tuple(sorted(pairs.items())),"OBSERVED","UNKNOWN",ids,"DIRECT_OBSERVED_ROSTER")
