"""Select scene participants from upright frame coordinates and existing measurements."""
from bisect import bisect_left
from math import hypot, isfinite, sqrt
from statistics import median

from .spatial_group import _valid_box


def _center(box):
    return box[0] + box[2] / 2, box[1] + box[3] / 2


def _point(point):
    return (isinstance(point, (tuple, list)) and len(point) == 2
            and all(type(v) in (int, float) and isfinite(v) and 0 <= v <= 1 for v in point))


def _standing_row(faces):
    """A row must span the frame at comparable scale, including its end members."""
    if len(faces) < 4:
        return []
    width = median(f["face_region"][2] for f in faces)
    height = median(f["face_region"][3] for f in faces)
    level = median(_center(f["face_region"])[1] for f in faces)
    row = [f for f in faces if .55 * width <= f["face_region"][2] <= 1.65 * width
           and abs(_center(f["face_region"])[1] - level) <= 1.25 * height]
    if (len(row) < max(4, .75 * len(faces))
            or any(f["face_region"][2] > 1.8 * width for f in faces)):
        return []
    positions = sorted(_center(f["face_region"])[0] for f in row)
    if (positions[-1] - positions[0] < max(.30, 4 * width)
            or max(b-a for a,b in zip(positions, positions[1:])) > .40):
        return []
    return row


def _head_matches(body, faces):
    head = body.get("head")
    if not _point(head):
        return []
    result = []
    for f in faces:
        x, y, w, h = f["face_region"]
        if x <= head[0] <= x+w and y <= head[1] <= y+h:
            result.append(f)
    return result if len(result) == 1 else []


def _prominence(face):
    box = face["face_region"]
    x, y = _center(box)
    # Re-measuring an eye crop can increase face_width_px without changing
    # the person's size in the photograph. Always compare upright extents.
    score = sqrt(box[2] * box[3]) / (1 + hypot(x-.5, y-.45))
    seen, total = face.get("attendance") or (0, 1)
    score *= 1 + .22 * seen / max(1, total)
    return score


def _near(a, b):
    ax, ay = _center(a)
    bx, by = _center(b)
    return (.67 * b[2] <= a[2] <= 1.5 * b[2]
            and abs(ax-bx) <= 2.8*b[2] and abs(ay-by) <= 1.15*b[3])


def _measured(face):
    return face.get("validity") == "VALID" and face.get("measurement") != "DETECTION_ONLY"


def _prominent_faces(faces):
    """Prefer measured anchors while keeping geometry as the fallback without landmarks."""
    candidates = [f for f in faces if _measured(f)] or faces
    scores = [_prominence(f) for f in candidates]
    cutoff = .72 * max(scores)
    return [f for f, score in zip(candidates, scores) if score >= cutoff]


def select_context(record, intent, scope):
    observations = record.face_evidence.get("face_observations", [])
    faces = [f for f in observations if f.get("significance") not in {"BACKGROUND", "PICTURED", "POSSIBLE_OUTSIDER"}
             and _valid_box(f.get("face_region"))]
    roles = record.quality_evidence.get("subject_policy", {}).get("roles", {})
    evidence = record.quality_evidence.get("subject_roles_v5", {})
    # Role classification marks a transient peripheral candidate only in an
    # eligible natural scene. Never use this for an explicit all-person scope.
    deferred = {k for k,v in evidence.items() if "TRANSIENT_PERIPHERAL_DETECTION" in v.get("supporting_signals", ())} if scope != "all" else set()
    faces = [f for f in faces if f["face_id"] not in deferred]
    bodies = []
    row = _standing_row(faces)
    selected = []
    body_ids = []
    body_faces = {}
    for i, body in enumerate(record.quality_evidence.get("variant_observation", {}).get("people", [])):
        key = f"body-{i}"
        if key in deferred or not _valid_box(body.get("region")) or roles.get(key) == "BACKGROUND" or evidence.get(key, {}).get("role") in {"BACKGROUND","PICTURED"}:
            continue
        idx = body.get("face_index")
        face = observations[idx] if type(idx) is int and 0 <= idx < len(observations) else None
        if face is not None and face.get("significance") in {"BACKGROUND","PICTURED"}:
            continue
        bodies.append((key, body))
        body_faces[key] = [face] if face is not None and face in faces else _head_matches(body, faces)
    nominated = {key for key,role in roles.items() if role == "PINNED"}
    if not nominated:
        nominated = {key for key,role in roles.items() if role == "SUBJECT"}
    if scope == "all":
        selected, body_ids = faces, [key for key,_ in bodies]
    elif nominated:
        body_ids = [key for key,_ in bodies if key in nominated or
                    any(f["face_id"] in nominated for f in body_faces[key])]
        selected = [f for f in faces if f["face_id"] in nominated or
                    any(f in body_faces[key] for key in body_ids)]
    elif row or intent == "GROUP":
        selected = row or faces
        body_ids = [key for key,_ in bodies if not body_faces[key] or any(f in selected for f in body_faces[key])]
    else:
        # A substantial body in the action area is independent evidence of a
        # participant. Keep the body even when its face could not be measured.
        sizes = {key: b["region"][2] * b["region"][3] for key,b in bodies}
        for key, body in bodies:
            x, _ = _center(body["region"])
            if .16 <= x <= .84 and body["region"][3] >= .18 and sizes[key] >= .45 * max(sizes.values()):
                body_ids.append(key)
                selected.extend(body_faces[key])
        # A comparable face beside an anchor can be a participant even when
        # its landmarks or body are missing.
        neighbors = faces
        if not body_ids and faces:
            selected = _prominent_faces(faces)
            neighbors = [f for f in faces if not _measured(f)]
        anchors = tuple(selected)
        for f in neighbors:
            if any(_near(f["face_region"], anchor["face_region"]) for anchor in anchors):
                selected.append(f)
    if deferred and not nominated:
        selected.extend(f for f in faces if "PERSISTENT_CENTRAL_PARTICIPANT" in evidence.get(f["face_id"], {}).get("supporting_signals", ()))
    chosen = {f["face_id"] for f in selected}
    return {"face_ids": [f["face_id"] for f in observations if f["face_id"] in chosen],
            "body_ids": body_ids, "unmeasured_body_ids": [key for key in body_ids if not body_faces[key]],
            "row_ids": [f["face_id"] for f in row], "coordinated_motion": False}


def _row_profile(record):
    ids = record.quality_evidence["subject_context"]["row_ids"]
    faces = [f for f in record.face_evidence.get("face_observations", []) if f["face_id"] in ids]
    measured = [f for f in faces if f.get("validity") == "VALID"
                and type(f.get("pitch")) in (int, float) and isfinite(f["pitch"])]
    if len(measured) < 3:
        return None
    xs, ys = zip(*(_center(f["face_region"]) for f in faces))
    return (len(faces), min(xs), max(xs), median(ys), measured)


def mark_coordinated_motion(records):
    """Record which members share a pronounced incline or change from a nearby upright row."""
    timed = sorted(((r.asset.captured_at, r, profile) for r in records
                    if (profile := _row_profile(r)) is not None), key=lambda item: (item[0], item[1].asset.asset_id))
    times = [item[0] for item in timed]
    for i, (when, record, (count, left, right, level, members)) in enumerate(timed):
        context = record.quality_evidence["subject_context"]
        typical_pitch = median(f["pitch"] for f in members)
        if abs(typical_pitch) < 18:
            continue
        sign = 1 if typical_pitch > 0 else -1
        # A short folder may start at the peak or segment the upright view
        # into a separate scene. A pronounced synchronous inclination across
        # the row supports the pose even without a temporal reference.
        inclined = [f["face_id"] for f in members if sign * f["pitch"] >= 25]
        if (len(members) >= .5*count and len(inclined) >= max(3, .6*len(members))
                and sum(f.get("eye_gaze") == "CAMERA" for f in members) < .5*len(members)):
            context.update(coordinated_motion=True, coordinated_face_ids=inclined, pose_basis="row_inclination")
        lo = max(i-8, bisect_left(times, when-12))
        for other_time, _, (n, x1, x2, y, baseline) in timed[lo:i+9]:
            if other_time > when+12:
                break
            typical = median(f["pitch"] for f in baseline)
            if (abs(count-n) > 1 or max(abs(left-x1), abs(right-x2), abs(level-y)) > .08
                    or abs(typical) > 13):
                continue
            changed = [f["face_id"] for f in members if sign * (f["pitch"] - typical) >= 17]
            if len(changed) >= .6*len(members):
                context.update(coordinated_motion=True, coordinated_face_ids=changed, pose_basis="neighboring_row")
                break
