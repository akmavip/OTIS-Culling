"""V5 edge evidence: independently supported outside role AND intrusion.

A border box alone is not a person intruding. This module is read-only;
policy owns automatic rejection and manual/selected participants take precedence.
"""
from __future__ import annotations

from math import isfinite
from statistics import median

EDGE_BAND=.08
POSE_BORDER_TOL=.02
FACE_BORDER_TOL=.005
BODY_WARN_AREA=.01
BODY_REJECT_AREA=.03
FACE_WARN_AREA=.005
FACE_REJECT_WIDTH=.04
SEGMENT_REJECT_AREA=.05
VERSION=1
EPS=1e-9


def _number(value):
    return type(value) in (int,float) and isfinite(value)


def _box(value):
    if not (isinstance(value,(list,tuple)) and len(value)==4 and all(_number(v) for v in value)):
        return None
    x,y,w,h=map(float,value)
    if min(w,h)<=0 or min(x,y)<-.05 or max(x+w,y+h)>1.05:
        return None
    left,top=max(0.,x),max(0.,y)
    right,bottom=min(1.,x+w),min(1.,y+h)
    return [left,top,right-left,bottom-top] if right>left and bottom>top else None


def _area(box):
    return box[2]*box[3]


def _distance(box, horizontal=False):
    x,y,w,h=box
    return min(x,1-x-w) if horizontal else min(x,y,1-x-w,1-y-h)


def _intersection(a,b):
    return max(0.,min(a[0]+a[2],b[0]+b[2])-max(a[0],b[0]))*max(0.,min(a[1]+a[3],b[1]+b[3])-max(a[1],b[1]))


def _center(b):
    return b[0]+b[2]/2,b[1]+b[3]/2


def _outside_role(key,box,anchors,outsiders):
    if key in outsiders:
        return [{"kind":"SPATIAL_GROUP_OUTSIDER","object_id":key}]
    # Explicit, separate peripheral region relative to a measured participant.
    # A missing face, low blur score, or generic BACKGROUND is not a signal.
    ax,_=_center(box)
    other=[]
    for aid,anchor in anchors:
        bx,_=_center(anchor)
        gap=max(0.,box[0]-anchor[0]-anchor[2],anchor[0]-box[0]-box[2])
        if abs(ax-bx)>=.20 and gap>=.08:
            other.append({"kind":"SEPARATED_PERIPHERAL_PERSON","anchor_id":aid,
                          "anchor_box":anchor,"horizontal_gap":round(gap,6)})
    if (ax<=.18 or ax>=.82) and len(other)==len(anchors) and other:
        return other
    return []


def _pose_cut(body,box):
    cuts=[]
    for item in body.get("edge_landmarks",[]):
        idx=item.get("index")
        p=item.get("point")
        if (type(idx)!=int or idx not in (0,7,8,11,12,13,14,15,16,23,24,25,26,27,28,29,30,31,32)
                or not isinstance(p,(list,tuple)) or len(p)!=2 or not all(_number(v) for v in p)
                or not all(_number(item.get(k)) and item[k]>=.55 for k in ("presence","visibility"))):
            continue
        x,y=p
        x0,y0,w,h=box
        sides=[]
        if x<0 and x0<=POSE_BORDER_TOL+EPS and y0-.15<=y<=y0+h+.15: sides.append("LEFT")
        if x>1 and x0+w>=1-POSE_BORDER_TOL-EPS and y0-.15<=y<=y0+h+.15: sides.append("RIGHT")
        if y<0 and y0<=POSE_BORDER_TOL+EPS and x0-.15<=x<=x0+w+.15: sides.append("TOP")
        if y>1 and y0+h>=1-POSE_BORDER_TOL-EPS and x0-.15<=x<=x0+w+.15: sides.append("BOTTOM")
        if sides:
            cuts.append({"kind":"POSE_LANDMARK_BEYOND_BORDER","index":idx,"point":list(p),
                         "sides":sides,"visibility":item["visibility"],"presence":item["presence"]})
    return cuts


def _entry(kind,key,box,source,role_signals,intrusion_signals,confirmed):
    dist=max(0.,_distance(box,kind=="face"))
    tol=FACE_BORDER_TOL if kind=="face" else POSE_BORDER_TOL
    return dict(version=VERSION,code="EDGE_INTRUDER",region=kind,box=box,area=round(_area(box),8),
                object_id=key,role="OUTSIDE_GROUP" if role_signals else "UNKNOWN",source=source,
                edge_contact=dist<=tol+EPS,edge_distance=round(dist,8),
                status="CONFIRMED" if confirmed else "SUSPECT",
                reason=("Người ngoài nhóm bị cắt tại mép khung, có bằng chứng độc lập." if confirmed else
                        "Vùng gần mép khung, chưa đủ bằng chứng để xác nhận người lọt khung."),
                corroboration={"role":role_signals,"intrusion":intrusion_signals})


def collect_edge_evidence(record, faces=None, bodies=None, settings=None):
    quality=record.quality_evidence
    faces=list(record.face_evidence.get("face_observations",[]) if faces is None else faces)
    pose=quality.get("variant_observation",{})
    measured=pose.get("status")=="MEASURED"
    bodies=list(pose.get("people",[]) if bodies is None else bodies) if pose.get("status") in {"MEASURED","UNKNOWN"} else []
    context=quality.get("subject_context",{})
    chosen_faces=set(context.get("face_ids",()))
    chosen_bodies=set(context.get("body_ids",()))
    manual=quality.get("subject_policy",{}).get("roles",{})
    protected={key for key,role in manual.items() if role in {"SUBJECT","PINNED"}}
    chosen_faces |= protected
    chosen_bodies |= protected
    from .spatial_group import spatial_group
    group=spatial_group(record,settings)
    outsiders=set(group.get("outsiders",())) if group.get("status")=="CONFIRMED" else set()
    params=(getattr(settings,"decision_policy",None) or {}).get("params",{})
    reject_area=params.get("edge_reject_min_area",BODY_REJECT_AREA)
    if not _number(reject_area) or not .01<=reject_area<=1: reject_area=BODY_REJECT_AREA
    blocked=bool(quality.get("merge_protected"))
    face_anchors=[(f["face_id"],b) for f in faces if f["face_id"] in chosen_faces
                  and f.get("significance") not in {"BACKGROUND","PICTURED"}
                  and (b:=_box(f.get("face_region"))) is not None]
    body_anchors=[]
    linked={}
    for i,body in enumerate(bodies):
        idx=body.get("face_index")
        key=f"body-{i}"
        if type(idx)==int and 0<=idx<len(faces): linked[key]=faces[idx]["face_id"]
        if key in chosen_bodies or linked.get(key) in chosen_faces:
            if (box:=_box(body.get("region"))) is not None: body_anchors.append((key,box))
    entries=[]
    represented=[]
    for i,body in enumerate(bodies):
        key=f"body-{i}"
        fid=linked.get(key)
        if key in chosen_bodies or fid in chosen_faces:
            continue
        face=next((f for f in faces if f["face_id"]==fid),None)
        if face is not None and face.get("significance")=="PICTURED":
            continue
        box=_box(body.get("region"))
        if box is not None and _distance(box)<=EDGE_BAND+EPS and _area(box)>=BODY_WARN_AREA-EPS:
            role=_outside_role(fid or key,box,body_anchors or face_anchors,outsiders)
            cut=_pose_cut(body,box)
            if measured and not blocked and role and not cut:
                from .body_edge_mask import body_mask_intrusion
                signal = body_mask_intrusion(pose, bodies, i, box, [*face_anchors, *body_anchors])
                if signal is not None:
                    cut.append(signal)
            # A substantial overlapping foreground body is independent intrusion
            # evidence only when outsider role was already established separately.
            for aid,anchor in body_anchors:
                fraction=_intersection(box,anchor)/min(_area(box),_area(anchor))
                if fraction>=.15 and box[2]>=.65*anchor[2]:
                    cut.append({"kind":"FOREGROUND_OCCLUSION","anchor_id":aid,"anchor_box":anchor,
                                "overlap_fraction":round(fraction,6)})
            confirm=bool(measured and not blocked and role and cut and _distance(box)<=POSE_BORDER_TOL+EPS
                         and _area(box)>=reject_area-EPS)
            entries.append(_entry("body",key,box,"pose",role,cut,confirm))
            represented.append((fid,box))
        for side,hand in sorted((body.get("hands") or {}).items()):
            hbox=_box((hand or {}).get("region"))
            if hbox is not None and _distance(hbox)<=EDGE_BAND+EPS:
                # Keep only one geometry for the same portion of a body.
                if any(_intersection(hbox,b)>=.8*_area(hbox) for _,b in represented):
                    continue
                entries.append(_entry("hand",key,hbox,"hand_"+side,[],[],False))
    for f in faces:
        key=f["face_id"]
        if key in chosen_faces or f.get("significance")=="PICTURED":
            continue
        box=_box(f.get("face_region"))
        if box is None or _distance(box,True)>EDGE_BAND+EPS or _area(box)<FACE_WARN_AREA-EPS:
            continue
        if any(fid==key or _intersection(box,b)>=.8*_area(box) for fid,b in represented):
            continue
        role=_outside_role(key,box,face_anchors,outsiders)
        cut=[]
        if face_anchors:
            typical=median(b[2] for _,b in face_anchors)
            if typical>0 and box[2]>=.65*typical:
                cut.append({"kind":"FOREGROUND_FACE_SCALE","anchor_ids":[k for k,_ in face_anchors],
                            "width_ratio":round(box[2]/typical,6)})
        invalid=f.get("validity")!="VALID" or f.get("measurement")=="DETECTION_ONLY"
        confirm=bool(not blocked and role and cut and invalid and _distance(box,True)<=FACE_BORDER_TOL+EPS
                     and box[2]>=FACE_REJECT_WIDTH-EPS)
        entries.append(_entry("face",key,box,"face",role,cut,confirm))
    # No segmentation authority until a separately validated G2.1 mask path exists.
    return entries


def confirmed_intruder(record,settings=None):
    """Revalidate stored typed evidence against measured regions and current roles."""
    saved=record.quality_evidence.get("edge_regions",[])
    if not isinstance(saved,list): return False
    return any(e["status"]=="CONFIRMED" and e in saved for e in collect_edge_evidence(record,settings=settings))
