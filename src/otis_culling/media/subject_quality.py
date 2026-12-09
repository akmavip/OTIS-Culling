"""V5 raw per-region observations and a replayable selected-subject view.

No thresholds for delivery decisions or manual overrides are changed here.
"""
from __future__ import annotations

from copy import deepcopy
from math import isfinite

import cv2
import numpy as np

from ..models.spatial_group import _valid_box


VERSION = 5
REGIONS = ("left_eye", "right_eye", "nose", "mouth")


def _number(x):
    return type(x) in (float, int) and isfinite(x)


def _unknown(reason):
    return {"state":"UNKNOWN","reason":reason}


def _exposure(rgb, box=None):
    if box is not None:
        if not _valid_box(box):
            return _unknown("INVALID_REGION")
        x,y,w,h=box
        H,W=rgb.shape[:2]
        left,top=max(0,int(np.floor(x*W+1e-8))),max(0,int(np.floor(y*H+1e-8)))
        right,bottom=min(W,int(np.ceil((x+w)*W-1e-8))),min(H,int(np.ceil((y+h)*H-1e-8)))
        rgb=rgb[top:bottom,left:right]
    if rgb.ndim!=3 or rgb.shape[2]!=3 or min(rgb.shape[:2])<4:
        return _unknown("INSUFFICIENT_PIXELS")
    gray=cv2.cvtColor(np.ascontiguousarray(rgb),cv2.COLOR_RGB2GRAY)
    count=int(gray.size)
    histogram=np.bincount(gray.ravel(),minlength=256)
    return dict(state="VALID",pixels=count,luma_mean=float(gray.mean()/255),
                contrast_std=float(gray.std()/255),dark_fraction=float(histogram[:30].sum()/count),
                clipped_fraction=float(histogram[249:].sum()/count),
                luma_histogram=histogram.tolist())


def _focus(face):
    value=face.get("normalized_face_blur")
    width=face.get("face_width_px")
    if (face.get("validity")!="VALID" or face.get("measurement")=="DETECTION_ONLY"
            or not _number(width) or width<80 or not _number(value) or value<0):
        return dict(state="UNKNOWN",reason="INSUFFICIENT_FACE_DETAIL",value=value if _number(value) else None)
    return dict(state="VALID",value=value,unit="normalized_face_sharpness",
                measured_width_px=width,source=face.get("measurement","PREVIEW"))


def _eyes(face):
    visibility=face.get("visibility",{})
    raw_eyes={key:face.get(key) for key in ("left_ear","right_ear","left_blink_score","right_blink_score")}
    raw_eyes={key:value if _number(value) else None for key,value in raw_eyes.items()}
    valid=(face.get("validity")=="VALID" and face.get("measurement")!="DETECTION_ONLY"
           and _number(face.get("face_width_px")) and face["face_width_px"]>=40
           and all(visibility.get(side)=="CLEAR" for side in ("left_eye","right_eye"))
           and all(raw_eyes[key] is not None and 0<=raw_eyes[key]<=1 for key in ("left_ear","right_ear")))
    return dict(state="VALID" if valid else "UNKNOWN",measurements=raw_eyes,
                reason=None if valid else "INSUFFICIENT_EYE_DETAIL")


def _occlusion(face):
    semantic=face.get("semantic_regions",{})
    return dict(state="UNKNOWN" if not semantic else "VALID",regions={
        name:data.get("state","UNKNOWN") for name,data in semantic.items()
        if name in REGIONS and isinstance(data,dict)})


def _face_raw(face,rgb):
    box=face.get("face_region")
    regions=face.get("region_boxes") or {k+"_eye":v for k,v in (face.get("eye_regions") or {}).items()}
    return dict(kind="face",box=deepcopy(box),focus=_focus(face),eyes=_eyes(face),
                exposure=_exposure(rgb,box) if rgb is not None and _valid_box(box) else _unknown("REGION_PIXELS_NOT_CAPTURED"),
                regions={name:_exposure(rgb,regions[name]) if rgb is not None and _valid_box(regions.get(name))
                         else _unknown("REGION_PIXELS_NOT_CAPTURED") for name in REGIONS},
                occlusion=_occlusion(face))


def _body_raw(body,rgb):
    box=body.get("region")
    return dict(kind="body",box=deepcopy(box),focus=_unknown("NO_FACE_FOCUS_MEASUREMENT"),
                eyes={"state":"NOT_APPLICABLE","reason":"BACK_SUPPORTED"} if body.get("orientation")=="BACK_SUPPORTED" else _unknown("FACE_UNMEASURED"),
                exposure=_exposure(rgb,box) if rgb is not None and _valid_box(box) else _unknown("REGION_PIXELS_NOT_CAPTURED"),
                regions={},occlusion=_unknown("BODY_OCCLUSION_NOT_MEASURED"))


def linked_focus_state(selected, bodies, faces):
    """Summary only: a linked measured face covers focus of its person, not body sharpness."""
    if not selected:
        return "UNKNOWN"
    from collections import Counter
    links=Counter(b.get("face_index") for b in bodies if type(b.get("face_index")) is int)
    for key,item in selected.items():
        if item.get("focus",{}).get("state")=="VALID":
            continue
        if not key.startswith("body-"):
            return "UNKNOWN"
        try:
            idx=bodies[int(key[5:])].get("face_index")
            if type(idx) is not int or idx<0 or links[idx]!=1:
                return "UNKNOWN"
            face=selected.get(faces[idx].get("face_id"),{})
        except (IndexError,ValueError):
            return "UNKNOWN"
        if face.get("focus",{}).get("state")!="VALID":
            return "UNKNOWN"
    return "VALID"


def measure_subject_quality(record, rgb=None):
    """Capture each ROI once, then derive a fresh view from current subject selection.

    Passing no pixels never decodes a file or calls a model. Missing evidence is
    explicitly unknown, not a defect or a favorable measurement.
    """
    q=record.quality_evidence
    faces=record.face_evidence.get("face_observations",[])
    bodies=q.get("variant_observation",{}).get("people",[])
    if rgb is not None:
        if not isinstance(rgb,np.ndarray) or rgb.dtype!=np.uint8 or rgb.ndim!=3 or rgb.shape[2]!=3:
            raise ValueError("expected upright uint8 RGB")
        raw={"version":VERSION,"regions":{f["face_id"]:_face_raw(f,rgb) for f in faces},
             "object_quality":{"exposure":_exposure(rgb),"focus":deepcopy(q.get("global_blur")),
                               "motion":deepcopy(q.get("motion_blur")),"tilt":deepcopy(q.get("frame_tilt"))}}
        raw["regions"].update({f"body-{i}":_body_raw(b,rgb) for i,b in enumerate(bodies)})
        q["subject_quality_raw_v5"]=raw
    else:
        raw=q.get("subject_quality_raw_v5",{})
    # Legacy measurements may supply raw focus/eye values, but never invented
    # ROI pixel measurements; the original raw record remains untouched.
    measurements=deepcopy(raw.get("regions",{}))
    for face in faces:
        key=face["face_id"]
        if key not in measurements or measurements[key].get("box")!=face.get("face_region"):
            measurements[key]=_face_raw(face,None)
    for i,body in enumerate(bodies):
        key=f"body-{i}"
        if key not in measurements or measurements[key].get("box")!=body.get("region"):
            measurements[key]=_body_raw(body,None)
    context=q.get("subject_context")
    face_ids=(context.get("face_ids",[]) if context is not None else
              [f["face_id"] for f in faces if f.get("significance") not in {"BACKGROUND","PICTURED"}])
    body_ids=context.get("body_ids",[]) if context is not None else [f"body-{i}" for i in range(len(bodies))]
    face_lookup={f["face_id"]:f for f in faces}
    face_ids=list(dict.fromkeys(key for key in face_ids if key in face_lookup and
                   face_lookup[key].get("significance") not in {"BACKGROUND","PICTURED"}))
    body_ids=list(dict.fromkeys(key for key in body_ids if key in {f"body-{i}" for i in range(len(bodies))}))
    selected={key:measurements[key] for key in [*face_ids,*body_ids]}
    for key in face_ids:
        f=face_lookup[key]
        selected[key]["eyes"]["observed_status"]=f.get("eye_status","UNKNOWN")
        if f.get("manual_obstruction"):
            selected[key]["occlusion"]["manual_obstruction"]=f["manual_obstruction"]
    validity=q.get("raw_evidence_v5",{})
    subject_state=("VALID" if selected and all(x["focus"]["state"]=="VALID" for x in selected.values()) else
                   "UNKNOWN" if selected else
                   "NOT_APPLICABLE" if validity.get("state")=="NOT_APPLICABLE" else "UNKNOWN")
    if q.get("delivery_roster_v9") and selected:
        # V9_AB_PATCH: only the derived Phase 2 coverage summary changes.
        # Per-region values and legacy decisions are not changed.
        subject_state=linked_focus_state(selected,bodies,faces)
    if validity.get("state")=="FAILED":
        subject_state="FAILED"
    out=dict(version=VERSION,subject_state=subject_state,selected_face_ids=face_ids,
             selected_body_ids=body_ids,subjects=selected,
             object_quality=deepcopy(raw.get("object_quality",{"exposure":_unknown("FRAME_PIXELS_NOT_CAPTURED"),
                           "focus":q.get("global_blur"),"motion":q.get("motion_blur"),"tilt":q.get("frame_tilt")})))
    q["subject_quality_v5"]=out
    return out


def modern_subject_quality(settings):
    policy = getattr(settings, "decision_policy", None) or {}
    from ..otis_profiles import policy_schema
    return getattr(settings, "workflow_version", 2) == 3 and bool(policy_schema(policy))


def measured_blur_faces(record, settings):
    """Return only measured, selected, genuine participants; preserve exact ROI."""
    from ..analysis import blur_threshold
    limit = blur_threshold(settings.blur_sensitivity)
    if limit is None:
        return []
    view = measure_subject_quality(record)
    roles = record.quality_evidence.get("subject_roles_v5", {})
    selected = view["subjects"]
    result = []
    for face in record.face_evidence.get("face_observations", []):
        key = face["face_id"]
        role = roles.get(key, {}).get("role")
        focus = selected.get(key, {}).get("focus", {})
        if (role in {"PRIMARY", "SECONDARY"} and focus.get("state") == "VALID"
                and _valid_box(face.get("face_region")) and focus["value"] < limit):
            result.append(face)
    return result

def subject_quality_summary(record, settings):
    """Selected IDs, regions, raw measurement validity and applicable defects.

    A view over the current subject roles, not a new inference or a disposition.
    """
    view = measure_subject_quality(record)
    roles = record.quality_evidence.get("subject_roles_v5", {})
    defects = {f["face_id"]: ["BLUR"] for f in measured_blur_faces(record, settings)}
    for key, entry in view["subjects"].items():
        entry["role"] = roles.get(key, {}).get("role", "UNKNOWN")
        entry["defects"] = defects.get(key, [])
    record.quality_evidence["subject_quality_v5"] = view
    return view
