"""Role evidence from upright geometry, context and explicit photographer policy."""
from __future__ import annotations

from math import hypot
from typing import TypedDict

from .spatial_group import _valid_box
from .subject_context import _center, _head_matches, _near, _prominent_faces, _standing_row


class RoleEvidence(TypedDict):
    role: str
    reason: str
    supporting_signals: list[str]
    region: list[float] | None
    confidence: str


def _evidence(role, reason, signals, box, confidence="HIGH"):
    return RoleEvidence(role=role, reason=reason, supporting_signals=list(signals),
                        region=list(box) if _valid_box(box) else None, confidence=confidence)


def classify_subject_roles(record, scene_members=(), *, contextual=False):
    """Never infer a print from blur, lack of pose or a stationary track.

    Face and body identity/geometry stay intact. A role is derived on every
    reclassification, and automatic labels never become photographer policy.
    """
    observations = record.face_evidence.get("face_observations", [])
    manual = record.quality_evidence.get("subject_policy", {}).get("roles", {})
    bodies = record.quality_evidence.get("variant_observation", {}).get("people", [])
    faces = {f["face_id"]: f for f in observations}
    people = {f"body-{i}": b for i, b in enumerate(bodies)}
    links = {}
    for key, b in people.items():
        idx = b.get("face_index")
        f = observations[idx] if type(idx) is int and 0 <= idx < len(observations) else None
        if f is None:
            matches = _head_matches(b, [v for v in faces.values() if _valid_box(v.get("face_region"))])
            f = matches[0] if len(matches)==1 else None
        if f is not None:
            links[key] = f["face_id"]
    result = {}
    for key, obj in {**faces, **people}.items():
        region = obj.get("face_region") if key in faces else obj.get("region")
        mark = manual.get(key)
        if mark in {"SUBJECT","PINNED","BACKGROUND"}:
            result[key] = _evidence("BACKGROUND" if mark == "BACKGROUND" else "PRIMARY",
                                    "Vai tr? do ng??i d?ng ch? ??nh.", ["MANUAL_"+mark], region)
        elif not _valid_box(region):
            result[key] = _evidence("UNKNOWN","Thi?u v?ng ?o h?p l?.",[],region,"LOW")
    # Explicit body role applies to a linked face, unless the face has its own mark.
    for body_id, face_id in links.items():
        mark = manual.get(body_id)
        if mark in {"SUBJECT","PINNED","BACKGROUND"} and manual.get(face_id) not in {"SUBJECT","PINNED","BACKGROUND"}:
            result[face_id] = _evidence("BACKGROUND" if mark == "BACKGROUND" else "PRIMARY",
                "Vai tr? th?n do ng??i d?ng ch? ??nh.", ["MANUAL_BODY_"+mark], faces[face_id].get("face_region"))
    eligible = {k:f for k,f in faces.items() if _valid_box(f.get("face_region")) and
                result.get(k,{}).get("role") != "BACKGROUND"}
    available_bodies = {k:b for k,b in people.items() if _valid_box(b.get("region")) and
                        result.get(k,{}).get("role") != "BACKGROUND" and
                        result.get(links.get(k),{}).get("role") != "BACKGROUND"}
    row = _standing_row(list(eligible.values()))
    primary = {k for k in eligible if result.get(k,{}).get("role") == "PRIMARY"}
    for f in row:
        key = f["face_id"]
        if key not in result:
            result[key] = _evidence("PRIMARY","Th?nh vi?n h?ng ng??i c?ng t? l?.",["STANDING_ROW"],f["face_region"])
        primary.add(key)
    sizes = {k:b["region"][2]*b["region"][3] for k,b in available_bodies.items()}
    body_anchors = set()
    for key,b in available_bodies.items():
        box = b["region"]
        cx,_ = _center(box)
        if (result.get(key,{}).get("role") == "PRIMARY" or
                .16 <= cx <= .84 and box[3] >= .18 and sizes[key] >= .45*max(sizes.values())):
            body_anchors.add(key)
            if key not in result:
                result[key] = _evidence("PRIMARY","Th?n ng??i trong v?ng ho?t ??ng ch?nh.",["BODY_ANCHOR"],box)
            fkey = links.get(key)
            if fkey in eligible:
                primary.add(fkey)
                if fkey not in result:
                    result[fkey] = _evidence("PRIMARY","M?t li?n k?t th?n ch? th?.",["BODY_HEAD_LINK","BODY_ANCHOR"],
                                             eligible[fkey]["face_region"])
    if not primary and not body_anchors and eligible:
        for anchor in _prominent_faces(list(eligible.values())):
            key = anchor["face_id"]
            primary.add(key)
            if key not in result:
                result[key] = _evidence("PRIMARY","V? tr? v? t? l? v?ng m?t n?i b?t.",["GEOMETRIC_PROMINENCE"],
                                         eligible[key]["face_region"],"MEDIUM")
    anchor_boxes = [eligible[k]["face_region"] for k in sorted(primary) if k in eligible]
    for key,f in eligible.items():
        if key in result:
            continue
        box = f["face_region"]
        if any(_near(box,a) for a in anchor_boxes):
            result[key] = _evidence("SECONDARY","C?ng t? l? v? g?n ch? th? ch?nh.",
                                    ["COMPARABLE_SCALE","NEAR_PARTICIPANT"],box,"MEDIUM")
            continue
        linked = key in links.values()
        attendance = f.get("attendance") or (0,0)
        rare = len(attendance)==2 and attendance[1]>=3 and attendance[0] <= .5*attendance[1]
        x,_ = _center(box)
        distant_small = bool(anchor_boxes) and all(
            box[2] < .55*a[2] and hypot(x-_center(a)[0],_center(box)[1]-_center(a)[1]) > 2.8*a[2]
            for a in anchor_boxes)
        if not linked and rare and distant_small and not .16 <= x <= .84:
            result[key] = _evidence("BACKGROUND","M?t nh?, t?ch xa ? bi?n v? xu?t hi?n ?t trong c?nh.",
                                     ["PERIPHERAL_SEPARATION","RELATIVE_SCALE","LOW_ATTENDANCE"],box,"MEDIUM")
        else:
            result[key] = _evidence("UNKNOWN","Ch?a ?? li?n k?t ?? x?c ??nh vai tr?.",
                                     ["NO_CONFIRMED_ROLE"],box,"LOW")
    for key,b in people.items():
        if key in result:
            continue
        f_role = result.get(links.get(key),{}).get("role")
        if f_role in {"PRIMARY","SECONDARY","BACKGROUND"}:
            result[key] = _evidence(f_role,"Theo li?n k?t v?ng m?t.",["BODY_HEAD_LINK"],b.get("region"),"MEDIUM")
        else:
            result[key] = _evidence("UNKNOWN","Ch?a ?? b?ng ch?ng vai tr? th?n.",[],b.get("region"),"LOW")
    # Resolve a competing foreground detection only from independent scene
    # attendance AND separated side geometry. Invalid landmarks alone never
    # demote a face. This remains a candidate, not a confirmed outside role.
    if contextual and not row and not any(v in {"PINNED", "SUBJECT"} for v in manual.values()):
        from .edge_evidence import EDGE_BAND, FACE_WARN_AREA
        anchors = []
        for key, f in eligible.items():
            seen = f.get("attendance", ())
            box = f["face_region"]
            if (f.get("validity") == "VALID" and f.get("match_confidence") == "HIGH"
                    and len(seen) == 2 and seen[0] == seen[1] and seen[0] >= 2
                    and .16 <= _center(box)[0] <= .84):
                anchors.append((key, box, seen[1]))
        peripheral = []
        for key, f in eligible.items():
            box = f["face_region"]
            seen = f.get("attendance", ())
            cx, _ = _center(box)
            if (f.get("validity") == "VALID" or f.get("measurement") != "DETECTION_ONLY"
                    or len(seen) != 2 or seen[0] >= seen[1]
                    or min(box[0], 1-box[0]-box[2]) > EDGE_BAND
                    or box[2]*box[3] < FACE_WARN_AREA or .18 < cx < .82):
                continue
            separated = [a for a in anchors if a[2] == seen[1] and
                         abs(cx-_center(a[1])[0]) >= .20 and
                         max(0.,box[0]-a[1][0]-a[1][2],a[1][0]-box[0]-box[2]) >= .08]
            if anchors and len(separated) == len(anchors):
                peripheral.append(key)
        if peripheral:
            for key, box, _ in anchors:
                result[key] = _evidence("PRIMARY", "Stable central participant in the scene.",
                                        ["PERSISTENT_CENTRAL_PARTICIPANT"], box)
            for key in peripheral:
                result[key] = _evidence("UNKNOWN", "Separate transient edge detection; evaluate intrusion separately.",
                                        ["TRANSIENT_PERIPHERAL_DETECTION"], faces[key]["face_region"], "MEDIUM")
                for body_id, face_id in links.items():
                    if face_id == key:
                        result[body_id] = _evidence("UNKNOWN", "Body linked to transient edge detection.",
                                                   ["TRANSIENT_PERIPHERAL_DETECTION"], people[body_id].get("region"), "MEDIUM")
    return result
