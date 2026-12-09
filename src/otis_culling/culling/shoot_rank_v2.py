"""Local editorial ranking with explicit metric comparability and abstention."""
from __future__ import annotations

from math import isfinite
from statistics import median


def _measured(v):
    return type(v) in (float,int) and isfinite(v) and v>=0


def _live_signal(row,view,settings):
    from ..models.expression import group_expression
    ids = set(view.participants)
    faces = [f for f in row.face_evidence.get("face_observations",()) if f.get("face_id") in ids]
    if not ids or len(faces)!=len(ids) or any(f.get("validity")!="VALID" for f in faces):
        return None
    if any(not _measured(f.get("normalized_face_blur")) or
           f.get("eye_status") not in {"OPEN","CLOSED"} for f in faces):
        return None
    if any(f.get("visibility",{}).get(k) not in {"CLEAR","UNCERTAIN"}
           for f in faces for k in ("left_eye","right_eye","mouth")):
        return None
    closed = sum(f["eye_status"]=="CLOSED" for f in faces)
    covered = sum(f["visibility"][k]!="CLEAR" for f in faces for k in ("left_eye","right_eye","mouth"))
    # Group completeness requires the weakest intended subject too, not a
    # high average obtained by ignoring a blurred rear-row member.
    focus = min(f["normalized_face_blur"] for f in faces)
    expression = group_expression(faces) if covered==0 else None
    facing = sum(f.get("head_direction")=="FRONT" and f.get("eye_gaze")=="CAMERA" for f in faces)
    return ("FACE", focus, closed, covered, expression if type(expression) in (float,int) and isfinite(expression) else None, facing)


def _signal(row,view,settings,evidence):
    if view.route=="UNKNOWN" or view.unresolved:
        return None
    if view.route=="LIVE":
        return _live_signal(row,view,settings)
    if view.route=="STATIC":
        # Focal ROI quality must be independently measured; never substitute
        # global Laplacian or blink score of the depicted face.
        focal = getattr(evidence,"focal_quality",lambda _:None)(row)
        if not focal or not _measured(focal.get("detail")) or not _measured(focal.get("exposure_penalty")):
            return None
        return ("OBJECT_ROI",focal["detail"],0,0,None,0,focal["exposure_penalty"])
    # Mixed object + live comparison needs comparable measurements for both.
    if view.route=="MIXED":
        live = _live_signal(row,view,settings)
        focal = getattr(evidence,"focal_quality",lambda _:None)(row)
        if live is None or not focal or not _measured(focal.get("detail")) or not _measured(focal.get("exposure_penalty")):
            return None
        return ("MIXED",*live[1:],focal["exposure_penalty"],focal["detail"])
    return None


def rank_shoot_members(context,candidates,settings,evidence):
    """Missing or incompatible metrics are not ranked as bad photographs."""
    signals = {}
    for row in candidates:
        signal = _signal(row,evidence.role_view(row),settings,evidence)
        if signal is not None:
            signals[row.asset.asset_id] = signal
    if not signals or len({s[0] for s in signals.values()})!=1:
        return ()
    best = max(s[1] for s in signals.values())
    expression_comparable = all(s[4] is not None for s in signals.values())
    mixed_best = max((s[7] for s in signals.values() if s[0]=="MIXED"),default=0)
    def key(aid):
        s=signals[aid]
        return (s[2],s[3],s[1]<.85*best,
                s[7]<.85*mixed_best if s[0]=="MIXED" else False,
                -s[5], -s[4] if expression_comparable else 0,
                s[6] if len(s)>6 else 0, -s[1],
                -s[7] if s[0]=="MIXED" else 0, aid)
    return tuple(sorted(signals,key=key))
