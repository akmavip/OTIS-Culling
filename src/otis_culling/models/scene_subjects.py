"""Local, scene-scoped correspondence and review policy for measured subjects."""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from math import dist, isfinite, log
from statistics import median

import numpy as np

from .spatial_group import spatial_group
from .subject_context import select_context, mark_coordinated_motion
from .face_observations import classify_face_observations, selected_subjects
from ..media.pose_warning import classify_tilt

INTENTS = {"GROUP": "Ảnh nhóm nhìn máy", "PORTRAIT": "Chân dung tạo dáng",
           "NATURAL": "Nhìn nhau / tự nhiên", "REPORTAGE": "Phóng sự"}
ROLES = {"AUTO": "Tự đánh giá", "SUBJECT": "Thuộc nhóm", "PINNED": "Ghim chủ thể", "BACKGROUND": "Người nền"}
EYE_LABELS = {"OPEN": "Mở", "CLOSED": "Nhắm rõ", "SQUINT_SMILE": "Nheo khi cười",
              "HEAD_DOWN": "Nhìn xuống", "UNKNOWN": "Khó xác định"}
REGIONS = {"left_eye": "mắt trái", "right_eye": "mắt phải", "nose": "mũi", "mouth": "miệng"}
FACE_CODES = {"BLUR", "EYES_CLOSED", "EYE_UNCERTAIN", "HEAD_DOWN_EYE"}
SCENE_CODES = {"AWAY_FROM_CAMERA", "FACE_REGION_UNCERTAIN", "FACE_NOT_VISIBLE", "POSSIBLE_OUTSIDER", "EDGE_INTRUDER", "TURNED_AWAY"}
EDGE = 0.08



def _face_list(record):
    return record.face_evidence.get("face_observations", [])


def _signature_distance(a, b):
    if not a or not b or len(a) != len(b):
        return None
    left, right = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if left.size % 3 or min(left.reshape(-1,3).std(axis=0).mean(),
                            right.reshape(-1,3).std(axis=0).mean()) < 6:
        return None
    # Keep most brightness difference but tolerate slight exposure variation.
    delta = left - right
    return float(np.mean(np.abs(delta - .65 * np.mean(delta))) / 255)


def _center(box):
    x, y, w, h = box
    return x + w / 2, y + h / 2


def _matches(refs, faces):
    """Mutual best appearance, with a separate spatial veto against position swaps."""
    costs = []
    for ref in refs:
        a = ref.get("face_region")
        row = []
        for face in faces:
            b = face.get("face_region")
            cost = _signature_distance(ref.get("face_signature"), face.get("face_signature"))
            if cost is None or not a or not b or min(a[2], b[2]) <= 0:
                row.append(1.)
                continue
            if abs(log(a[2] / b[2])) > .48:
                cost = 1.
            row.append(cost)
        costs.append(row)
    if not refs or not faces:
        return []
    values = np.array(costs)
    pairs = []
    for i, row in enumerate(values):
        j = int(np.argmin(row))
        column = values[:, j]
        if row[j] > .09 or int(np.argmin(column)) != i:
            continue
        if any(len(axis) > 1 and np.partition(axis, 1)[1] - row[j] < .025 for axis in (row, column)):
            continue
        if dist(_center(refs[i]["face_region"]), _center(faces[j]["face_region"])) > .10:
            continue
        pairs.append((i, j))
    return pairs


def _person_id(record, face):
    token = f"{record.asset.asset_id}/{face['face_id']}"
    return sha256(token.encode()).hexdigest()[:12]


def _track_faces(records):
    anchor = min(records, key=lambda row: (-sum(bool(f.get("face_signature")) for f in _face_list(row)),
                                          row.asset.asset_id))
    refs = _face_list(anchor)
    tracks = defaultdict(list)
    for row in records:
        faces = _face_list(row)
        indexes = {} if row is anchor else {j: i for i, j in _matches(refs, faces)}
        for j, face in enumerate(faces):
            face.setdefault("face_id", f"face-{j}")
            if j in indexes:
                raw = refs[indexes[j]]
                raw.setdefault("face_id", f"face-{indexes[j]}")
                person = _person_id(anchor, raw)
            else:
                person = _person_id(row, face)
            face["scene_person_id"] = person
            tracks[person].append((row, face))
    return tracks


def _measure_track(track, scene_length):
    samples = []
    for _, face in track:
        eyes = (face.get("left_ear"), face.get("right_ear"))
        vis = face.get("visibility_measured", {})
        if (face.get("head_direction") == "FRONT" and face.get("validity") == "VALID"
                and all(vis.get(k) == "CLEAR" for k in ("left_eye", "right_eye"))
                and (face.get("normalized_face_blur") or 0) >= .04
                and all(type(x) in (int, float) and .09 <= x <= .55 for x in eyes)
                and max(eyes) < min(eyes) * 1.7 and (face.get("smile") or 0) < .5
                and (face.get("blink_score") is None or face["blink_score"] < .30)):
            samples.append(sum(eyes) / 2)
    baseline = round(float(np.percentile(samples, 80)), 4) if len(samples) >= 3 else None
    images = defaultdict(list)
    for _, face in track:
        for key, signature in face.get("region_signatures", {}).items():
            if face.get("visibility_measured", {}).get(key) == "CLEAR":
                images[key].append(signature)
    # A temporal median requires independent frames. A two-frame difference alone cannot
    # tell which face region changed, nor can local texture determine the occluding object.
    typical = {k: np.median(v, axis=0).tolist() for k, v in images.items() if len(v) >= 3}
    centers = [((f["face_region"][0] + f["face_region"][2] / 2), (f["face_region"][1] + f["face_region"][3] / 2))
               for _, f in track if f.get("face_region")]
    spread = (round(float(max(np.std([c[0] for c in centers]), np.std([c[1] for c in centers]))), 5)
              if len(centers) >= 3 else None)
    pitches = [face["pitch"] for _, face in track if type(face.get("pitch")) in (int, float) and isfinite(face["pitch"])]
    pitch_baseline = round(float(median(pitches)), 2) if len(pitches) >= 3 else None
    for row, face in track:
        face["match_confidence"] = "HIGH" if len(track) >= 2 else "UNKNOWN"
        face["open_ear_baseline"] = baseline
        face["pitch_baseline"] = pitch_baseline
        face["track_center_spread"] = spread
        visibility = dict(face.get("visibility_measured", {}))
        differences = {}
        for key, reference in typical.items():
            score = _signature_distance(reference, face.get("region_signatures", {}).get(key))
            if score is not None:
                differences[key] = score
        for key, score in differences.items():
            if len(differences) > 2 and score > max(.19, median(differences.values()) + .12):
                visibility[key] = "UNCERTAIN"
        face["visibility"] = visibility
        manual = row.quality_evidence.get("subject_policy", {}).get("roles", {}).get(face["face_id"])
        face["significance"] = manual if manual in {"PINNED", "SUBJECT", "BACKGROUND"} else "SUBJECT"
        face["attendance"] = [len(track), scene_length]


def _subject_warnings(record, settings):
    faces = _face_list(record)
    policy = record.quality_evidence.get("subject_policy", {})
    snapshot = getattr(settings, "decision_policy", None)
    params = (snapshot or {}).get("params", {})
    scope = params.get("subject_scope", "primary") if snapshot else "all"
    context = record.quality_evidence.get("subject_context", {})
    ids = context.get("face_ids")
    selected = {id(face) for face in selected_subjects(faces, scope, ids)}
    group_size = len(selected)
    intent = record.quality_evidence["effective_scene_intent"]
    issues = record.decision.issues
    prior_face_failure = bool(issues & {"BLUR", "EYES_CLOSED"})
    issues.difference_update(SCENE_CODES)
    record.quality_evidence["edge_regions"] = []
    if faces:
        for f in faces:
            note = policy.get("annotations", {}).get(f["face_id"])
            f["manual_obstruction"] = note or None
            side = {"LEFT_HAIR": "left_eye", "RIGHT_HAIR": "right_eye"}.get(note)
            if side:
                f.setdefault("visibility", {})[side] = "UNCERTAIN"
            measured_gaze = f.setdefault("eye_gaze_measured", f.get("eye_gaze", "UNKNOWN"))
            clear_eyes = all(f.get("visibility", {}).get(k) == "CLEAR" for k in ("left_eye","right_eye"))
            f["eye_gaze"] = measured_gaze if clear_eyes else "UNKNOWN"
        issues.difference_update(FACE_CODES)
        classified = classify_face_observations(faces, settings, subject_ids=ids)
        aligned = context.get("coordinated_face_ids", ())
        closed = [f["face_id"] for f in faces if id(f) in selected and f.get("eye_status") == "CLOSED"]
        posed = ({f["face_id"] for f in faces if f.get("posed_closed")}
                 if params.get("allow_posed_closed_eyes", True) else set())
        if "EYES_CLOSED" in classified["issues"] and closed and all(key in aligned or key in posed for key in closed):
            classified["issues"].remove("EYES_CLOSED")
            classified["eye_status"] = "UNKNOWN"
        from ..media.subject_quality import modern_subject_quality, measured_blur_faces
        if modern_subject_quality(settings):
            classified["issues"] = sorted((set(classified["issues"]) - {"BLUR"}) |
                                          ({"BLUR"} if measured_blur_faces(record, settings) else set()))
        elif context.get("unmeasured_body_ids") and "BLUR" in classified["issues"]:
            classified["issues"].remove("BLUR")
        record.eye_status = classified["eye_status"]
        record.face_evidence.update(classified)
        issues.update(classified["issues"])
        if not snapshot and intent != "GROUP":
            issues.discard("HEAD_DOWN_EYE")
        # The duplicate service reuses a snapshot of the technical verdict when
        # rebuilding variants. Keep it in sync with the newly classified subject.
        relation = record.quality_evidence.get("burst_v3")
        technical_keep = (relation.get("original_auto_keep", record.decision.auto_keep)
                          if relation is not None else record.decision.auto_keep)
        review_only = bool(record.face_evidence.get("review_only")) or any(
            value.startswith(("MODEL_REVIEW_ONLY", "MODEL_PROVIDER_UNCALIBRATED_REVIEW_ONLY",
                              "OFFICIAL_MODEL_RESEARCH_ONLY")) for value in record.diagnostics)
        if record.status == "OK" and "UNREADABLE" not in issues and not review_only:
            if issues & {"BLUR", "EYES_CLOSED"}:
                technical_keep = False
            elif prior_face_failure:
                technical_keep = True
        if relation is not None:
            relation["original_auto_keep"] = technical_keep
        record.decision.auto_keep = technical_keep
    for f in faces:
        f["review_regions"] = []
        if id(f) not in selected:
            continue
        boxes = f.get("region_boxes", {})
        if f.get("manual_obstruction") in {"HAND", "FLOWERS", "FOREGROUND"}:
            issues.add("FACE_REGION_UNCERTAIN")
            f["review_regions"].append({"code": "FACE_REGION_UNCERTAIN", "region": "face", "box": f.get("face_region")})
        for name, value in f.get("visibility", {}).items():
            if value == "UNCERTAIN":
                issues.add("FACE_REGION_UNCERTAIN")
                f["review_regions"].append({"code": "FACE_REGION_UNCERTAIN", "region": name,
                                            "box": boxes.get(name) or f.get("face_region")})
        if group_size >= 3 and (f.get("head_direction") in ("DOWN", "SIDE")
                                  or f.get("eye_gaze") in ("DOWN", "SIDE")):
            issues.add("AWAY_FROM_CAMERA")
            f["review_regions"].append({"code": "AWAY_FROM_CAMERA", "region": "face",
                                        "box": f.get("face_region")})

    bodies = record.quality_evidence.get("variant_observation", {}).get("people", [])
    missing = []
    for i, body in enumerate(bodies):
        if body.get("face_index") is not None or not body.get("region"):
            continue
        body_id = f"body-{i}"
        role = policy.get("roles", {}).get(body_id, "AUTO")
        missing.append({"face_id": body_id, "body_region": body["region"], "significance": role})
    record.quality_evidence["unlocated_faces"] = missing
    record.quality_evidence.pop("turned_away_note", None)
    unmeasured = context.get("unmeasured_body_ids", ())
    if len(selected) + len(unmeasured) >= 3:
        turned = [f for f in faces if id(f) in selected and type(f.get("yaw")) in (int, float) and isfinite(f["yaw"]) and abs(f["yaw"]) >= 70]
        turned += [b for i, b in enumerate(bodies) if f"body-{i}" in context.get("body_ids", ()) and b.get("orientation") == "BACK_SUPPORTED"]
        if turned:
            issues.add("TURNED_AWAY")
            record.quality_evidence["turned_away_note"] = (
                "Nhiều người cùng quay — có thể cố ý" if len(turned) >= 2
                else "Một người quay lệch khi cả nhóm nhìn máy")

    evidence = spatial_group(record, settings)
    record.quality_evidence["outsider_group"] = evidence
    from .edge_evidence import collect_edge_evidence
    record.quality_evidence["edge_regions"] = collect_edge_evidence(record, faces, bodies, settings)
    if record.quality_evidence["edge_regions"]:
        issues.add("EDGE_INTRUDER")
    if evidence["status"] == "CONFIRMED":
        issues.add("POSSIBLE_OUTSIDER")
        for person in subjects(record):
            if person["face_id"] in evidence["outsiders"] and person.get("significance") != "BACKGROUND":
                person["significance"] = "POSSIBLE_OUTSIDER"
    issues.discard("TILT_WARNING")
    angle = record.quality_evidence.get("frame_tilt", {}).get("measured_degrees")
    tilt = classify_tilt(angle, enabled=settings.tilt_enabled and not policy.get("accept_tilt", False),
                         threshold_deg=settings.intentional_tilt_deg)
    if tilt.issue_code:
        issues.add(tilt.issue_code)


def _smiling_blink(face, settings, tau):
    required = ("left_ear", "right_ear", "left_blink_score", "right_blink_score",
                "face_width_px", "normalized_face_blur", "smile", "squint", "pitch", "yaw")
    if not all(type(face.get(k)) in (float, int) and isfinite(face[k]) for k in required):
        return False
    return (face.get("eye_status") == "UNKNOWN" and face.get("validity") == "VALID"
            and face["face_width_px"] >= 80 and face["normalized_face_blur"] >= .035
            and face.get("head_direction") == "FRONT" and face.get("eye_gaze") not in {"SIDE", "DOWN"}
            and face["smile"] >= .5 and face["squint"] >= .70 and not face.get("manual_obstruction")
            and min(face["left_ear"], face["right_ear"]) >= 0
            and max(face["left_ear"], face["right_ear"]) <= settings.minimum_eye_openness
            and min(face["left_blink_score"], face["right_blink_score"]) >= tau
            and all(face.get("visibility", {}).get(key) == "CLEAR" for key in ("left_eye", "right_eye")))


def _open_at_similar_expression(current, peer):
    if peer.get("eye_status") != "OPEN" or peer.get("head_direction") != "FRONT":
        return False
    values = ("pitch", "yaw", "smile", "left_ear", "right_ear", "left_blink_score", "right_blink_score")
    if not all(type(peer.get(k)) in (int, float) and isfinite(peer[k]) for k in values):
        return False
    return (peer["smile"] >= .5 and abs(current["smile"] - peer["smile"]) < .25
            and abs(current["pitch"] - peer["pitch"]) <= 8 and abs(current["yaw"] - peer["yaw"]) <= 10
            and min(peer["left_ear"], peer["right_ear"]) > 1.6 * max(current["left_ear"], current["right_ear"]))


def _link_open_eye_alternatives(rows, settings):
    from ..face import _tau
    tau = _tau(settings.eye_sensitivity)
    if tau is None or len(rows) < 2:
        return
    ordered = sorted(rows, key=lambda r: (r.asset.captured_at, r.asset.relative_path.casefold(), r.asset.asset_id))
    for i, row in enumerate(ordered):
        context = row.quality_evidence["subject_context"]
        if context["coordinated_motion"]:
            continue
        faces = _face_list(row)
        disputed = {j for j, f in enumerate(faces) if f["face_id"] in context["face_ids"]
                    and _smiling_blink(f, settings, tau)}
        if not disputed:
            continue
        # Check direct appearance and location in nearby frames. A widely
        # used scene anchor can lack the second participant in a portrait.
        neighbors = sorted(ordered[max(i-8, 0):i+9], key=lambda r: abs(r.asset.captured_at-row.asset.captured_at))
        for peer in neighbors:
            if (peer is row or abs(peer.asset.captured_at-row.asset.captured_at) > 5 or peer.decision.override is False
                    or peer.status != "OK" or peer.asset.pair_conflict or peer.quality_evidence.get("source_requires_reanalysis")):
                continue
            peer_faces = _face_list(peer)
            positive = next(((faces[a], peer_faces[b]) for a,b in _matches(faces, peer_faces)
                             if a in disputed and peer_faces[b]["face_id"] in peer.quality_evidence["subject_context"]["face_ids"]
                             and _open_at_similar_expression(faces[a], peer_faces[b])), None)
            if positive:
                target, reference = positive
                context["eye_alternative"] = dict(asset_id=peer.asset.asset_id, face_id=target["face_id"],
                    peer_face_id=reference["face_id"], box=target["face_region"], peer_box=reference["face_region"],
                    prompt="So hai tấm: chọn biểu cảm này hay tấm cùng người cười với hai mắt mở?")
                target["comparison_asset_id"] = peer.asset.asset_id
                break


def mark_posed_closed(tracks, records):
    """Closed eyes that look deliberate: closed in every frame of a person, or two faces touching."""
    from .eye_votes import closed_votes
    for track in tracks.values():
        for _, face in track:
            face["posed_closed"] = False
    for track in tracks.values():
        if len(track) >= 3 and all(closed_votes(face)[0] >= 2 for _, face in track):
            for _, face in track:
                face["posed_closed"] = True
    for record in records:
        closed = [f for f in _face_list(record) if closed_votes(f)[0] >= 2 and f.get("face_region")]
        for i, first in enumerate(closed):
            for second in closed[i + 1:]:
                width = (first["face_region"][2] + second["face_region"][2]) / 2
                if dist(_center(first["face_region"]), _center(second["face_region"])) < 1.2 * width:
                    first["posed_closed"] = second["posed_closed"] = True


def assign_auto_roles(record, scene_members=(), *, contextual=False):
    """Derive display significance from V5 role evidence, not image sharpness."""
    from .subject_roles_v5 import classify_subject_roles
    evidence = classify_subject_roles(record, scene_members, contextual=contextual)
    record.quality_evidence["subject_roles_v5"] = evidence
    manual = record.quality_evidence.get("subject_policy", {}).get("roles", {})
    for face in _face_list(record):
        key = face["face_id"]
        face.pop("static_picture", None)
        role = evidence[key]["role"]
        mark = manual.get(key)
        face["significance"] = (mark if mark in {"SUBJECT","PINNED","BACKGROUND"}
                                else "SUBJECT" if role in {"PRIMARY","SECONDARY"}
                                else role)


def analyze_scene_subjects(scene_members, settings):
    if not scene_members or getattr(settings, "workflow_version", 2) < 3:
        return
    tracks = _track_faces(scene_members)
    for track in tracks.values():
        _measure_track(track, len(scene_members))
    mark_posed_closed(tracks, scene_members)
    snapshot = getattr(settings, "decision_policy", None)
    params = (snapshot or {}).get("params", {})
    default_intent = {"group_camera": "GROUP", "posed": "PORTRAIT"}.get(params.get("scene_intent"), "NATURAL")
    from ..otis_profiles import policy_schema
    for row in scene_members:
        intent = row.quality_evidence.get("subject_policy", {}).get("intent", default_intent)
        contextual = (bool(policy_schema(snapshot)) and intent in {"NATURAL","REPORTAGE"}
                      and params.get("subject_scope","primary") == "primary"
                      and not row.quality_evidence.get("merge_protected"))
        assign_auto_roles(row, scene_members, contextual=contextual)
        row.quality_evidence["effective_scene_intent"] = intent
        if snapshot:
            row.quality_evidence["subject_context"] = select_context(row, intent, params.get("subject_scope", "primary"))
        else:
            row.quality_evidence.pop("subject_context", None)
        from ..otis_profiles import delivery_enabled
        if delivery_enabled(settings):
            from .delivery_roster import annotate_roster
            annotate_roster(row)
        else:
            row.quality_evidence.pop("delivery_roster_v9", None)
    if snapshot:
        mark_coordinated_motion(scene_members)
    for row in scene_members:
        _subject_warnings(row, settings)
    _link_missing_bodies(scene_members)
    for track in tracks.values():
        clear = [(row, face) for row, face in track if face["eye_status"] == "OPEN"
                 and face.get("head_direction") == "FRONT" and face.get("eye_gaze") == "CAMERA"
                 and all(face.get("visibility", {}).get(k) == "CLEAR" for k in REGIONS)]
        for row, face in track:
            face.pop("comparison_asset_id", None)
            if clear and face["significance"] not in {"BACKGROUND","PICTURED"} and (row, face) not in clear:
                other, _ = min(clear, key=lambda p: (abs(p[0].asset.captured_at - row.asset.captured_at),
                                                     p[0].asset.asset_id))
                face["comparison_asset_id"] = other.asset.asset_id
    if snapshot:
        _link_open_eye_alternatives(scene_members, settings)
    from ..media.subject_quality import subject_quality_summary
    for row in scene_members:
        subject_quality_summary(row, settings)


def _link_missing_bodies(rows):
    """Extend a scene track to missing-face frames using an independent torso crop."""
    from io import BytesIO
    from PIL import Image
    if not any(r.quality_evidence.get("unlocated_faces") for r in rows):
        return
    observations = {}
    for row in rows:
        people = row.quality_evidence.get("variant_observation", {}).get("people", [])
        if not people:
            continue
        image = None
        try:
            with Image.open(BytesIO(row.thumbnail_png)) as source:
                image = source.convert("RGB")
        except (OSError, ValueError):
            pass
        bodies = []
        for i, person in enumerate(people):
            box = person.get("region")
            if not box or min(box[2:]) <= 0:
                continue
            index = person.get("face_index")
            faces = _face_list(row)
            f = faces[index] if type(index) is int and 0 <= index < len(faces) else None
            body = {"face_region": box, "local_id": f"body-{i}", "face": f}
            if image is not None:
                x, y, w, h = box
                left, top, right, bottom = (round((x + w*.24)*image.width), round((y + h*.22)*image.height),
                                             round((x + w*.76)*image.width), round((y + h*.53)*image.height))
                if right - left >= 12 and bottom - top >= 12:
                    crop = image.crop((left, top, right, bottom)).resize((6, 6), Image.Resampling.BOX)
                    body["face_signature"] = np.asarray(crop).reshape(-1).tolist()
            bodies.append(body)
        if image is not None:
            image.close()
        observations[row.asset.asset_id] = bodies
    if not observations:
        return
    key = min(observations, key=lambda k: (-sum(bool(b.get("face_signature")) for b in observations[k]),
                                          -sum(b["face"] is not None for b in observations[k]), k))
    anchor = observations[key]
    tracks = defaultdict(list)
    for row in rows:
        bodies = observations.get(row.asset.asset_id, [])
        pairs = [(i, i) for i in range(len(anchor))] if row.asset.asset_id == key else _matches(anchor, bodies)
        for i, j in pairs:
            tracks[i].append((row, bodies[j]))
    for i, track in tracks.items():
        face_ids = {body["face"]["scene_person_id"] for _, body in track if body["face"] is not None}
        if len(track) < 2 or len(face_ids) > 1:
            continue
        reference = next(iter(face_ids), "body-" + key + "-" + str(i))
        clear = [row for row, body in track if body["face"] is not None]
        for row, body in track:
            for missing in row.quality_evidence.get("unlocated_faces", []):
                if missing["face_id"] == body["local_id"]:
                    missing.update(scene_person_id=reference, match_confidence="HIGH")
                    if clear:
                        peer = min(clear, key=lambda r: (abs(r.asset.captured_at - row.asset.captured_at),
                                                         r.asset.asset_id))
                        missing["comparison_asset_id"] = peer.asset.asset_id


def subjects(record):
    return [*_face_list(record), *record.quality_evidence.get("unlocated_faces", [])]


def update_policy(records, asset_id, local_roles, annotations, intent, accept_tilt):
    if intent not in INTENTS:
        raise ValueError("Ý đồ cảnh không hợp lệ.")
    source = next(row for row in records if row.asset.asset_id == asset_id)
    known = {p["face_id"]: p for p in subjects(source)}
    if not set(local_roles) <= set(known) or any(role not in ROLES for role in local_roles.values()):
        raise ValueError("Vị trí chủ thể đã thay đổi. Hãy mở lại cảnh.")
    for row in records:
        policy = row.quality_evidence.setdefault("subject_policy", {})
        policy.update(intent=intent, accept_tilt=bool(accept_tilt))
        roles = policy.setdefault("roles", {})
        for local, value in local_roles.items():
            person = known[local]
            for other in subjects(row):
                same = row is source and other["face_id"] == local
                matched = (person.get("scene_person_id") and other.get("scene_person_id") == person["scene_person_id"]
                           and (person.get("match_confidence") == "HIGH" or other.get("match_confidence") == "HIGH"))
                if same or matched:
                    if value == "AUTO":
                        roles.pop(other["face_id"], None)
                    else:
                        roles[other["face_id"]] = value
    source.quality_evidence["subject_policy"].setdefault("annotations", {}).update(annotations)
