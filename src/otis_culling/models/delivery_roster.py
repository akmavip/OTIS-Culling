"""Conservative, episode-local roster evidence; never an enrolled identity."""
from __future__ import annotations

from math import hypot
import numpy as np

from .face_identity import valid_box
from ..storage.identity_cache import normalize_vector

MATCH_MIN = .64
MATCH_MARGIN = .09


def annotate_roster(record):
    q = record.quality_evidence
    ctx = q.get("subject_context", {})
    roles = q.get("subject_roles_v5", {})
    faces = record.face_evidence.get("face_observations", [])
    people = q.get("variant_observation", {}).get("people", [])
    chosen = set(ctx.get("face_ids", ()))
    body_ids = set(ctx.get("body_ids", ()))
    missing = set(ctx.get("unmeasured_body_ids", ()))
    uncertain = False
    # V9_AB_PATCH: retain independent high-confidence primary/secondary role
    # evidence even if legacy primary-only quality scope did not select a face.
    extra_faces=set()
    for face in faces:
        fid=face.get("face_id")
        role=roles.get(fid,{})
        if (fid not in chosen and face.get("significance") not in {"BACKGROUND","PICTURED"}
                and face.get("validity")=="VALID" and valid_box(face.get("face_region"))
                and role.get("role") in {"PRIMARY","SECONDARY"} and role.get("confidence")=="HIGH"
                and set(role.get("supporting_signals",())) & {"BODY_HEAD_LINK","STANDING_ROW"}):
            extra_faces.add(fid)
    chosen.update(extra_faces)
    unresolved_faces=[]
    unresolved_bodies=[]
    linked = {}
    bodies = {}
    for i, body in enumerate(people):
        key = f"body-{i}"
        idx = body.get("face_index")
        fid = faces[idx].get("face_id") if type(idx) is int and 0 <= idx < len(faces) else None
        if roles.get(key, {}).get("role") == "BACKGROUND" or roles.get(fid, {}).get("role") == "BACKGROUND":
            continue
        if key not in body_ids:
            uncertain = True
            unresolved_bodies.append(key)
        elif valid_box(body.get("region")):
            bodies[key] = list(body["region"])
            if fid in chosen:
                if fid in linked:
                    uncertain = True
                linked[fid] = key
            elif key not in missing:
                uncertain = True
        else:
            uncertain = True
    selected = {}
    for f in faces:
        fid = f.get("face_id")
        if roles.get(fid, {}).get("role") == "BACKGROUND":
            continue
        if fid not in chosen:
            uncertain = True
            unresolved_faces.append(fid)
            continue
        if valid_box(f.get("face_region")):
            selected[fid] = list(f["face_region"])
        else:
            uncertain = True
    if chosen - set(selected) or missing - set(bodies):
        uncertain = True
    visible = len(selected)
    total = visible + len(missing)
    if not total:
        scene = (not faces and not people and record.face_evidence.get("eye_status") == "NO_FACE"
                 and q.get("variant_observation", {}).get("status") == "MEASURED")
        kind = "SCENE" if scene else "UNKNOWN"
    elif uncertain:
        kind = "UNKNOWN"
    else:
        kind = "SOLO" if total == 1 else "DUO" if total == 2 else "GROUP"
    # V9_PHASE2: no independent print/statue classifier is available. Do not
    # invent a static role or suppress existing eye/blur checks.
    roster = dict(kind=kind, visible_count=visible, actual_count=total,
                  confidence="UNKNOWN" if kind == "UNKNOWN" or missing else "OBSERVED",
                  faces=selected, bodies=bodies, linked=linked, missing=sorted(missing),
                  static_role="UNKNOWN",
                  unresolved_faces=sorted(x for x in unresolved_faces if isinstance(x,str)),
                  unresolved_bodies=sorted(unresolved_bodies),
                  unlinked_faces=sorted(set(selected)-set(linked)),
                  independently_supported_faces=sorted(extra_faces))
    q["delivery_roster_v9"] = roster
    return roster


def match_faces(left, right, left_vectors, right_vectors):
    """Unique mutual nearest neighbors, also against competing identities."""
    a, b = sorted(left), sorted(right)
    if not a or not b:
        return None
    av = [normalize_vector(left_vectors.get(k)) for k in a]
    bv = [normalize_vector(right_vectors.get(k)) for k in b]
    if any(v is None for v in av + bv):
        return None
    scores = np.asarray(av) @ np.asarray(bv).T
    pairs = {}
    for i, key in enumerate(a):
        j = int(scores[i].argmax())
        value = float(scores[i, j])
        if value < MATCH_MIN or int(scores[:, j].argmax()) != i:
            continue
        row = np.delete(scores[i], j)
        col = np.delete(scores[:, j], i)
        if (row.size and value - float(row.max()) < MATCH_MARGIN
                or col.size and value - float(col.max()) < MATCH_MARGIN):
            continue
        pairs[key] = b[j]
    return pairs


def complete_match(a, b, av, bv):
    if a["kind"] == "UNKNOWN" or b["kind"] == "UNKNOWN" or a["missing"] or b["missing"]:
        return None
    if a["kind"] == b["kind"] == "SCENE":
        return {}
    if a["actual_count"] != b["actual_count"] or not a["actual_count"]:
        return None
    pairs = match_faces(a["faces"], b["faces"], av, bv)
    return pairs if pairs is not None and len(pairs) == len(a["faces"]) == len(b["faces"]) else None


def _near_box(a, b):
    if not valid_box(a) or not valid_box(b):
        return False
    ax, ay = a[0]+a[2]/2, a[1]+a[3]/2
    bx, by = b[0]+b[2]/2, b[1]+b[3]/2
    return (.65 <= a[2]/b[2] <= 1.55 and .65 <= a[3]/b[3] <= 1.55
            and hypot(ax-bx, ay-by) <= .22*max(a[2], b[2], a[3], b[3]))


def bridged_occlusion(before, middle, after, av, mv, bv):
    """One missing face, same two complete anchors, independently supported body."""
    if (before["kind"] not in {"DUO", "GROUP"} or middle["kind"] == "UNKNOWN"
            or len(middle["missing"]) != 1 or before["actual_count"] != middle["actual_count"]):
        return False
    ends = complete_match(before, after, av, bv)
    left = match_faces(middle["faces"], before["faces"], mv, av)
    right = match_faces(middle["faces"], after["faces"], mv, bv)
    if ends is None or left is None or right is None or len(left) != middle["visible_count"] or len(right) != len(left):
        return False
    if any(ends.get(v) != right.get(k) for k,v in left.items()):
        return False
    absent = set(before["faces"]) - set(left.values())
    if len(absent) != 1:
        return False
    fid = next(iter(absent))
    body = middle["bodies"].get(middle["missing"][0])
    left_body = before["bodies"].get(before["linked"].get(fid))
    right_body = after["bodies"].get(after["linked"].get(ends[fid]))
    return all(x is not None for x in (body,left_body,right_body)) and _near_box(body,left_body) and _near_box(body,right_body)
