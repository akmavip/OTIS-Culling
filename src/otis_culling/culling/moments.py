"""Editorial substitution within a short burst, with direct source and subject checks."""
from __future__ import annotations

from functools import lru_cache
from hashlib import file_digest
from math import dist, isfinite
import os

import cv2
import numpy as np
from PIL import Image, ImageOps

from ..sources.fingerprints import _identity, _safe_stat
from .geometric_match import verify_pair_geometry
from .moment_cache import _Unavailable, _source_key, compare_sources, preview
from .variants import PairFinding, _vector_distance

# seconds, permitted motion within a tile, median and lower-tail structural agreement.
STYLES = {"strict": (2., 4, .91, .76), "balanced": (5., 7, .83, .59),
          "compact": (8., 9, .77, .51)}


def _preview(record):
    return preview(record, _read_preview)


def _single_capture(source):
    if source.format != "MPO":
        return source.format in {"JPEG", "PNG"} and getattr(source, "n_frames", 1) == 1
    entries = getattr(source, "mpinfo", {}).get(0xB002, [])
    if len(entries) != source.n_frames or not entries:
        return False
    primary = entries[0].get("Attribute", {})
    if primary.get("MPType") != "Baseline MP Primary Image" or not primary.get("RepresentativeImageFlag"):
        return False
    width, height = source.size
    for i, entry in enumerate(entries[1:], 1):
        child = entry.get("Attribute", {})
        if (child.get("MPType") not in {"Large Thumbnail (VGA Equivalent)", "Large Thumbnail (Full HD Equivalent)"}
                or not child.get("DependentChildImageFlag") or not 0 < entry.get("Size", 0) < entries[0]["Size"]):
            return False
        source.seek(i)
        if source.width > width or source.height > height or source.size == (width, height):
            return False
    source.seek(0)
    return True


def _read_preview(path, expected, identity, *, max_side=640):
    """Build upright comparisons only from the original whose hash was measured."""
    try:
        with path.open("rb") as fh:
            if _identity(os.fstat(fh.fileno())) != identity or file_digest(fh, "sha256").hexdigest() != expected:
                return None
            fh.seek(0)
            with Image.open(fh) as source:
                if not _single_capture(source):
                    return None
                source.draft("RGB", (max_side, max_side))
                with ImageOps.exif_transpose(source) as upright:
                    upright.thumbnail((max_side, max_side), Image.Resampling.BILINEAR)
                    image = np.asarray(upright.convert("RGB"))
            if _identity(os.fstat(fh.fileno())) == identity and _identity(_safe_stat(path)) == identity:
                return image
    except (OSError, ValueError, SyntaxError, EOFError, KeyError, IndexError, MemoryError, Image.DecompressionBombError):
        return None


def _box(value):
    if (isinstance(value, (tuple, list)) and len(value) == 4
            and all(type(x) in (float, int) and isfinite(x) for x in value) and min(value[2:]) > 0):
        return value
    return None


def _center(box):
    return (box[0] + box[2] / 2, box[1] + box[3] / 2)


def _central_tile(point):
    x, y = point
    return .23 < x < .77 and .15 < y < .87


def _matched(left, right, center):
    """Mutual nearest geometry in adjacent aligned frames, independent of detector order."""
    if not left or not right:
        return []
    costs = np.array([[dist(center(a), center(b)) for b in right] for a in left])
    out = []
    for i, values in enumerate(costs):
        j = int(values.argmin())
        if values[j] <= .09 and int(costs[:, j].argmin()) == i:
            out.append((left[i], right[j]))
    return out


def _faces(rec):
    group = rec.quality_evidence.get("effective_scene_intent") == "GROUP"
    chosen = rec.quality_evidence.get("subject_context", {}).get("face_ids", ())
    faces = []
    for f in rec.face_evidence.get("face_observations", ()):
        box = _box(f.get("face_region"))
        if not box or f.get("significance") == "BACKGROUND":
            continue
        # In a wide documentary frame, a tiny peripheral bystander can flicker
        # in and out of face detection while the same action remains visible.
        x, _ = _center(box)
        if (box[2] >= .04 or group or f.get("significance") == "PINNED" or .17 < x < .83
                or (f.get("face_id") in chosen and (f.get("face_width_px") or 0) >= 80)):
            faces.append(f)
    return faces


def _delta(a, b, field):
    values = a.get(field), b.get(field)
    if all(type(v) in (int, float) and isfinite(v) for v in values):
        return abs(values[0] - values[1])
    return 0.


def _region_metrics(a, b, boxes):
    """Compare the interior of a detected region, independently of landmark geometry."""
    if len(boxes) != 2 or not all(_box(box) for box in boxes):
        return None
    return compare_sources(a, b, _read_preview, _compare_regions, tuple(tuple(box) for box in boxes))


def _compare_regions(left, right, boxes):
    samples = []
    bright = []
    for image, box in zip((left, right), boxes):
        h,w = image.shape[:2]
        x,y,bw,bh = box
        crop = image[max(0,round(y*h)):min(h,round((y+bh)*h)), max(0,round(x*w)):min(w,round((x+bw)*w))]
        if min(crop.shape[:2]) < 6:
            return None
        patch = cv2.resize(crop, (32,24), interpolation=cv2.INTER_LINEAR)
        gray = cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY).astype(np.float32)
        if gray.std() < 7:
            return None
        samples.append(gray)
        oral = patch[5:19, 5:27].astype(np.int16)
        bright.append(float(np.mean((oral.min(axis=2) > 125) & (np.ptp(oral, axis=2) < 40))))
    left, right = samples
    # Permit a tiny detector rounding error while checking the interior detail.
    template = left[2:-2, 2:-2]
    _, corr, _, (dx,dy) = cv2.minMaxLoc(cv2.matchTemplate(right, template, cv2.TM_CCOEFF_NORMED))
    delta = template - right[dy:dy+template.shape[0], dx:dx+template.shape[1]]
    tail = float(np.quantile(np.abs(delta - np.median(delta)), .90))
    return corr, tail, abs(bright[0] - bright[1])


def _read_expression_preview(path, expected, identity):
    return _read_preview(path, expected, identity, max_side=1600)


def _compare_expression_regions(left, right, regions):
    # Establish that each original preview actually contains detail at this
    # scale before using the comparison's normalized sampling grid.
    for boxes, min_width, min_height in regions:
        for image, (x, y, width, height) in zip((left, right), boxes):
            h, w = image.shape[:2]
            if (round((x + width) * w) - round(x * w) < min_width
                    or round((y + height) * h) - round(y * h) < min_height):
                return "insufficient_resolution"
    return tuple(_compare_regions(left, right, boxes) for boxes, _, _ in regions)


def _native_crops(key, regions, side):
    """Read real source ROIs at native resolution, never cache decoded images."""
    path, expected, identity = key
    try:
        with path.open("rb") as stream:
            if (_identity(os.fstat(stream.fileno())) != identity
                    or file_digest(stream, "sha256").hexdigest() != expected):
                return None
            stream.seek(0)
            with Image.open(stream) as source:
                if not _single_capture(source) or source.width * source.height > 40_000_000:
                    return None
                with ImageOps.exif_transpose(source) as upright:
                    width, height = upright.size
                    bounds = []
                    for boxes, min_width, min_height in regions:
                        box = _in_frame_box(boxes[side])
                        if box is None:
                            return None
                        x, y, w, h = box
                        rect = (round(x * width), round(y * height),
                                round((x + w) * width), round((y + h) * height))
                        if rect[2] - rect[0] < min_width or rect[3] - rect[1] < min_height:
                            return None
                        bounds.append(rect)
                    if sum((r-l)*(b-t) for l,t,r,b in bounds) > 4_000_000:
                        return None
                    crops = []
                    for rect in bounds:
                        with upright.crop(rect) as crop:
                            crops.append(np.array(crop.convert("RGB")))
            if (_identity(os.fstat(stream.fileno())) == identity
                    and _identity(_safe_stat(path)) == identity):
                return crops
    except (OSError, ValueError, SyntaxError, EOFError, KeyError, IndexError,
            MemoryError, Image.DecompressionBombError):
        return None


@lru_cache(maxsize=512)
def _native_expression_comparison(left, right, regions):
    crops_a = _native_crops(left, regions, 0)
    if crops_a is None:
        raise _Unavailable
    crops_b = _native_crops(right, regions, 1)
    if crops_b is None:
        raise _Unavailable
    boxes = ((0., 0., 1., 1.),) * 2
    # Cache the scalar measurements only; native crops die with this call.
    return tuple(_compare_regions(a, b, boxes) for a, b in zip(crops_a, crops_b))


def _native_expression_metrics(a, b, regions):
    if not 1 <= len(regions) <= 3:
        return None
    try:
        # Directional template residuals must not depend on caller order.
        # Use a single chronological direction, never the better of two.
        if (a.asset.captured_at, a.asset.asset_id) < (b.asset.captured_at, b.asset.asset_id):
            a, b = b, a
            regions = tuple((boxes[::-1], width, height) for boxes, width, height in regions)
        return _native_expression_comparison(_source_key(a), _source_key(b), regions)
    except (OSError, _Unavailable, cv2.error, MemoryError):
        return None


def _similar_face_measurements(f, g):
    smiles = (f.get("smile"), g.get("smile"))
    if not all(type(score) in (int, float) and isfinite(score) and 0 <= score <= 1 for score in smiles):
        return False
    limits = (("yaw", -180., 180., 2.), ("pitch", -180., 180., 2.),
              ("jaw_open", 0., 1., .02),
              ("left_ear", 0., 1., .075), ("right_ear", 0., 1., .075))
    # The EAR limit is the existing significant eye-opening difference in
    # compare_variants, used here only to veto an expression tolerance.
    for name, low, high, limit in limits:
        values = (f.get(name), g.get(name))
        if (not all(type(value) in (int, float) and isfinite(value) and low <= value <= high for value in values)
                or abs(values[0] - values[1]) > limit):
            return False
    return (f.get("eye_status") in {"OPEN", "CLOSED"} and f["eye_status"] == g.get("eye_status")
            and _delta(f, g, "squint") <= .30)


def _verify_borderline_smile(a, b, f, g, style):
    from .scenes import KEY, has_deliverable_source

    scene = a.quality_evidence.get(KEY, {}).get("scene_id")
    if (not isinstance(scene, str) or not scene.strip() or scene != b.quality_evidence.get(KEY, {}).get("scene_id")
            or a.asset.root != b.asset.root or a.asset.path.parent != b.asset.path.parent):
        return False
    for record in (a, b):
        stamp = record.asset.captured_at
        if (not has_deliverable_source(record) or record.face_count < 1
                or record.quality_evidence.get("merge_protected") or record.decision.override is not None
                or record.asset.media_type == "RAW" or record.asset.companions
                or record.asset.timestamp_confidence not in {"EXIF", "PROVIDED"}
                or type(stamp) not in (int, float) or not isfinite(stamp) or stamp <= 0):
            return False
    if abs(a.asset.captured_at - b.asset.captured_at) > STYLES[style][0]:
        return False
    bodies = [(r.quality_evidence.get("variant_observation") or {}).get("people", ()) for r in (a, b)]
    if not all(isinstance(people, (list, tuple)) for people in bodies) or sorted(map(len, bodies)) == [0, 1]:
        return False

    identity = f.get("scene_person_id")
    if (not isinstance(identity, str) or not identity.strip() or identity != g.get("scene_person_id")
            or any(face.get("validity") != "VALID" or face.get("match_confidence") != "HIGH"
                   or face.get("manual_obstruction") for face in (f, g))
            or not _similar_face_measurements(f, g)):
        return False

    gaze = (f.get("eye_gaze"), g.get("eye_gaze"))
    known_gaze = {"CAMERA", "SIDE", "DOWN"}
    unknown_gaze = not all(value in known_gaze for value in gaze)
    if not unknown_gaze and gaze[0] != gaze[1]:
        return False
    # If gaze is unclassified, require independent agreement on both source
    # eye regions as well as the measured eye openness and the mouth.
    regions = [("mouth", 24, 10)]
    if unknown_gaze:
        regions.extend((("left_eye", 16, 6), ("right_eye", 16, 6)))
    pairs = []
    for name, width, height in regions:
        if any((face.get("visibility") or {}).get(name) != "CLEAR" for face in (f, g)):
            return False
        boxes = tuple(_in_frame_box((face.get("region_boxes") or {}).get(name)) for face in (f, g))
        if any(box is None for box in boxes):
            return False
        if name == "mouth" and abs(boxes[0][3] / boxes[0][2] - boxes[1][3] / boxes[1][2]) > .02:
            return False
        pairs.append((boxes, width, height))

    regions = tuple(pairs)
    try:
        patches = compare_sources(a, b, _read_preview, _compare_expression_regions, regions)
        if patches == "insufficient_resolution":
            patches = compare_sources(a, b, _read_expression_preview, _compare_expression_regions, regions)
        if patches == "insufficient_resolution":
            patches = _native_expression_metrics(a, b, regions)
    except cv2.error:
        return False
    if patches is None or patches == "insufficient_resolution":
        return False
    return (all(patch is not None and patch[0] >= .90 and patch[1] <= 24 for patch in patches)
            and patches[0][2] < .035)


def _verify_unselected_mouth(a, b, f, g, style):
    """Resolve only a mouth-only discrepancy on an uncertain, unselected face.

    The exception is pair-local and requires the existing duplicate-body
    proof; it is not permission to omit a face from subject or safety checks.
    """
    from .body_dedup import representative_body
    from .burst import _subjects, significant_change
    from .scenes import KEY, has_deliverable_source
    from .variants import _identity as person_identity

    scene = a.quality_evidence.get(KEY, {}).get("scene_id")
    if (style not in STYLES or not isinstance(scene, str) or not scene.strip()
            or scene != b.quality_evidence.get(KEY, {}).get("scene_id")
            or a.asset.root != b.asset.root or a.asset.path.parent != b.asset.path.parent
            or a.face_count != b.face_count or a.face_count < 2):
        return False
    identity = f.get("scene_person_id")
    if not isinstance(identity, str) or not identity.strip() or identity != g.get("scene_person_id"):
        return False
    raw = []
    for record, face in ((a, f), (b, g)):
        quality = record.quality_evidence
        stamp = record.asset.captured_at
        if (not has_deliverable_source(record) or record.decision.override is not None
                or quality.get("merge_protected") or quality.get("edge_regions")
                or record.asset.media_type == "RAW" or record.asset.companions
                or record.asset.timestamp_confidence not in {"EXIF", "PROVIDED"}
                or type(stamp) not in (int, float) or not isfinite(stamp) or stamp <= 0):
            return False
        obs = quality.get("variant_observation") or {}
        people = obs.get("people")
        faces = record.face_evidence.get("face_observations", ())
        if (obs.get("status") != "MEASURED" or not isinstance(people, (tuple, list))
                or not all(isinstance(person, dict) for person in people)
                or (obs.get("body_edge_mask") or {}).get("matches")
                or not isinstance(faces, (tuple, list)) or len(faces) != record.face_count):
            return False
        raw.append(people)
        face_id = face.get("face_id")
        role = (quality.get("subject_roles_v5") or {}).get(face_id, {})
        manual_roles = (quality.get("subject_policy") or {}).get("roles", {})
        if (not isinstance(face_id, str) or not face_id
                or face.get("validity") != "VALID" or face.get("match_confidence") != "HIGH"
                or face.get("significance") != "UNKNOWN" or face.get("eye_status") != "UNKNOWN"
                or face.get("manual_obstruction") or role.get("role") != "UNKNOWN"
                or role.get("confidence") != "LOW"
                or face_id in (quality.get("subject_context") or {}).get("face_ids", ())
                or face_id in manual_roles
                or not all((face.get("visibility") or {}).get(part) == "UNCERTAIN"
                           for part in ("left_eye", "right_eye", "mouth", "nose"))
                or sum(item.get("scene_person_id") == identity for item in faces if isinstance(item, dict)) != 1
                or any(type(person.get("face_index")) is int and
                       0 <= person["face_index"] < len(faces) and
                       faces[person["face_index"]].get("face_id") == face_id for person in people)):
            return False

    if abs(a.asset.captured_at - b.asset.captured_at) > STYLES[style][0] or sorted(map(len, raw)) != [1, 2]:
        return False
    for field in ("yaw", "pitch"):
        values = (f.get(field), g.get(field))
        if not all(type(value) in (int, float) and isfinite(value) for value in values) or abs(values[0]-values[1]) > 2.:
            return False
    selected = [_subjects(a), _subjects(b)]
    if list(map(len, selected)) != list(map(len, raw)):
        return False
    doubled = 0 if len(raw[0]) == 2 else 1
    retained = representative_body((a, b)[doubled], selected[doubled])
    if retained is None:
        return False
    selected[doubled] = [retained]
    linked = person_identity(a, selected[0][0])
    if not linked or linked != person_identity(b, selected[1][0]) or linked == identity:
        return False
    if significant_change(a, b, subjects=selected) is not None:
        return False

    face_boxes = tuple(_in_frame_box(face.get("face_region")) for face in (f, g))
    mouth_boxes = tuple(_in_frame_box((face.get("region_boxes") or {}).get("mouth")) for face in (f, g))
    if any(box is None for box in face_boxes + mouth_boxes):
        return False
    patches = _native_expression_metrics(a, b, ((face_boxes, 24, 24), (mouth_boxes, 16, 6)))
    if not patches or any(patch is None for patch in patches):
        return False
    full, mouth = patches
    return full[0] >= .95 and full[1] <= 12 and mouth[0] >= .90 and mouth[1] <= 24 and mouth[2] < .035


def _face_change(a, b, style):
    contexts = [r.quality_evidence.get("subject_context", {}) for r in (a,b)]
    if all(ctx.get("row_ids") for ctx in contexts) and bool(contexts[0].get("coordinated_motion")) != bool(
            contexts[1].get("coordinated_motion")):
        return PairFinding("VARIANT", "Cả hàng chuyển giữa dáng đứng và động tác đồng loạt.", "body")
    left, right = _faces(a), _faces(b)
    pairs = _matched(left, right, lambda f: _center(f["face_region"]))
    matched_ids = {id(f) for pair in pairs for f in pair}
    for f in (*left, *right):
        if id(f) not in matched_ids and (f["face_region"][2] >= .045 or f.get("significance") == "PINNED"
                                           or a.quality_evidence.get("effective_scene_intent") == "GROUP"):
            return PairFinding("REVIEW", "Có khuôn mặt quan trọng chưa đối chiếu được.", "face")
    for f, g in pairs:
        # Properties of the detected lips and mouth corners survive old cached
        # sessions, even when the smile scores of two expressions are identical.
        for key, known in (("head_direction", {"FRONT","DOWN","SIDE"}), ("eye_gaze", {"CAMERA","DOWN","SIDE"})):
            if f.get(key) in known and g.get(key) in known and f[key] != g[key]:
                return PairFinding("VARIANT", "Chủ thể đổi hướng mặt hoặc hướng nhìn.", "face")
        pose_change = _delta(f,g,"pitch") > 10 or _delta(f,g,"yaw") > 13
        if max(f["face_region"][2], g["face_region"][2]) < .043:
            # The source crop can resolve facial features even in a wide shot.
            if not all(x.get("validity") == "VALID" and (x.get("face_width_px") or 0) >= 80 for x in (f,g)):
                continue
        limit = {"strict":.058, "balanced":.078, "compact":.12}[style]
        mouths = [_box((x.get("region_boxes") or {}).get("mouth")) for x in (f,g)]
        gap = abs(mouths[0][3]/mouths[0][2] - mouths[1][3]/mouths[1][2]) if all(mouths) else 0.
        mouth_change = gap > limit
        if limit < gap < 1.55 * limit:
            patch = _region_metrics(a, b, mouths)
            if patch and patch[0] >= .87 and patch[1] <= 28 and patch[2] < .045:
                mouth_change = False
        smile_threshold = limit * 3
        smile_delta = _delta(f, g, "smile")
        smile_change = smile_delta > smile_threshold
        if (smile_change and smile_delta <= smile_threshold * 1.05 and not mouth_change and not pose_change
                and _verify_borderline_smile(a, b, f, g, style)):
            smile_change = False
        if (mouth_change and not smile_change and not pose_change
                and _verify_unselected_mouth(a, b, f, g, style)):
            mouth_change = False
        if mouth_change or smile_change or pose_change:
            return PairFinding("VARIANT", "Chủ thể đổi nụ cười, độ mở miệng hoặc góc mặt.", "face")
        if f.get("manual_obstruction") or g.get("manual_obstruction"):
            return PairFinding("REVIEW", "Vùng mặt quan trọng đã được đánh dấu bị che.", "face")
    return None


def _bodies(record):
    quality = record.quality_evidence
    roles = quality.get("subject_policy", {}).get("roles", {})
    chosen = quality.get("subject_context", {}).get("body_ids", ())
    group = quality.get("effective_scene_intent") == "GROUP"
    faces = record.face_evidence.get("face_observations", ())
    observations = []
    for i, body in enumerate(quality.get("variant_observation", {}).get("people", ())):
        key = f"body-{i}"
        face_index = body.get("face_index")
        face = faces[face_index] if type(face_index) is int and 0 <= face_index < len(faces) else {}
        role = roles.get(key) or roles.get(face.get("face_id"))
        if role == "BACKGROUND":
            continue
        nominated = role in {"PINNED", "SUBJECT"}
        required = nominated or group or key in chosen
        box = _box(body.get("region"))
        if box and (required or box[2] >= .09):
            observations.append((body, required, nominated))
    return observations


def _stable_arm_pixels(a, b, people, joints):
    # In a side portrait a foreshortened shoulder makes small movements huge
    # in shoulder-normalized coordinates. Verify both ends on both sources.
    points = []
    for record, person in zip((a, b), people):
        size = record.quality_evidence.get("variant_observation", {}).get("size", ())
        center = person.get("center", ())
        shoulder = person.get("shoulder_px")
        if (len(size) != 2 or min(size) <= 0 or len(center) != 2 or
                not isinstance(shoulder, (float, int)) or not 0 < shoulder < .045 * size[0]):
            return False
        points.append([(center[0] + person["pose"][j][0] * shoulder / size[0],
                        center[1] + person["pose"][j][1] * shoulder / size[1]) for j in joints])
    for first, second in zip(*points):
        if dist(first, second) > .025:
            return False
        for x, y in (first, second):
            if not (.06 <= x <= .94 and .045 <= y <= .955):
                return False
            box = (x - .06, y - .045, .12, .09)
            patch = _region_metrics(a, b, [box, box])
            if not patch or patch[0] < .95 or patch[1] > 14:
                return False
    return True


def _body_change(a, b, style, *, bodies=None):
    left, right = (_bodies(a), _bodies(b)) if bodies is None else bodies
    pairs = _matched(left, right, lambda obs: _center(obs[0]["region"]))
    if bodies is not None and not pairs:
        return PairFinding("REVIEW", "Chưa đối chiếu được cùng chủ thể trong hai ảnh.", "body",
                           basis="body_unverified")
    matched = {id(obs[0]) for pair in pairs for obs in pair}
    for body, required, nominated in (*left, *right):
        if not required or id(body) in matched:
            continue
        # A missing detection can be harmless. Verify that person's actual
        # region in both originals instead of relying on central frame tiles.
        patch = _region_metrics(a, b, [body["region"], body["region"]])
        if patch and (patch[0] < .89 or patch[1] > 24):
            return PairFinding("VARIANT", "Vùng ảnh chứa chủ thể khác nhau ở hai khung.", "body",
                               basis="body_region_change")
        if nominated or not patch:
            return PairFinding("REVIEW", "Chưa đối chiếu được cùng chủ thể trong hai ảnh.", "body",
                               basis="body_unverified")
    scale = {"strict":.78, "balanced":1., "compact":1.18}[style]
    for (p, required_p, _), (q, required_q, _) in pairs:
        from .variants import action_conflict
        if "hand_state" in p or "hand_state" in q:
            conflict = action_conflict(p, q)
            if conflict and conflict.endswith("unresolved"):
                return PairFinding("REVIEW", "Chưa xác định được cử chỉ hoặc chủ bàn tay.", "body",
                                   basis="body_unverified")
        for side, label in (("left","trái"), ("right","phải")):
            hands = [x.get("hands", {}).get(side, {}).get("shape") for x in (p,q)]
            delta = _vector_distance(*hands)
            if delta is not None and delta > .32 * scale:
                boxes = [x.get("hands", {}).get(side, {}).get("region") for x in (p, q)]
                patch = _region_metrics(a, b, boxes)
                if not patch or patch[0] < .89 or patch[1] > 28:
                    return PairFinding("VARIANT", f"Cử chỉ ngón tay {label} thay đổi.", side + "_hand")
        # A jumping pose detector is weak evidence on a tiny or occluded wrist.
        # A coherent displacement of adjacent upper-body joints is more reliable.
        pose = [x.get("pose", {}) for x in (p,q)]
        for elbow, wrist in (("13","15"), ("14","16")):
            deltas = [_vector_distance(pose[0].get(j), pose[1].get(j)) for j in (elbow, wrist)]
            if all(v is not None and v > .60 * scale for v in deltas):
                if len(left) == len(right) == 1 and _stable_arm_pixels(a, b, (p, q), (elbow, wrist)):
                    continue
                return PairFinding("VARIANT", "Vị trí cánh tay chủ thể thay đổi.", "body")
        boxes = [p["region"], q["region"]]
        if (required_p or required_q) and not all(_central_tile(_center(box)) for box in boxes):
            # Matching torso locations does not establish the same action at the edge.
            patch = _region_metrics(a, b, boxes)
            if not patch:
                return PairFinding("REVIEW", "Chưa xác minh được vùng chủ thể ở mép khung.", "body",
                                   basis="body_unverified")
            if patch[0] < .89 or patch[1] > 24:
                return PairFinding("VARIANT", "Vùng chủ thể ở mép khung thay đổi giữa hai ảnh.", "body",
                                   basis="body_region_change")
    return None


def _image_agreement(left, right, radius, support=None):
    """Compare local appearance while allowing the camera and people to move slightly."""
    if min(*left.shape[:2], *right.shape[:2]) < 80:
        return None
    h, w = left.shape[:2]
    if abs((w/h) / (right.shape[1]/right.shape[0]) - 1) > .025:
        return None
    size = (round(200*w/max(w,h)), round(200*h/max(w,h)))
    left, right = (cv2.resize(im, size, interpolation=cv2.INTER_AREA) for im in (left, right))
    if support is None:
        color = np.abs(left.mean(axis=(0,1)) - right.mean(axis=(0,1))).max()
    else:
        # Area resampling must not mix valid pixels with warp padding.
        support = cv2.resize(support.astype(np.float32), size, interpolation=cv2.INTER_AREA) >= 1.0 - 1e-6
        if not support.any():
            return None
        color = np.abs(left[support].mean(axis=0) - right[support].mean(axis=0)).max()
    gray_a, gray_b = (cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) for im in (left, right))
    height, width = gray_a.shape
    scores = []
    local_change = False
    # Uniform regions cannot prove the same gesture. Insist on a reasonable
    # number of textured tiles, including the center of the frame.
    center_scores = []
    for y in range(4, height-15, 20):
        for x in range(4, width-15, 20):
            tile = gray_a[y:y+20, x:x+20]
            if tile.std() < 7:
                continue
            area_bounds = np.s_[max(0,y-radius):y+20+radius, max(0,x-radius):x+20+radius]
            if support is not None and not support[area_bounds].all():
                continue
            area = gray_b[area_bounds]
            _, score, _, (dx, dy) = cv2.minMaxLoc(cv2.matchTemplate(area, tile, cv2.TM_CCOEFF_NORMED))
            scores.append(score)
            if _central_tile(((x+10)/width, (y+10)/height)):
                center_scores.append(score)
                if score < .53:
                    best = area[dy:dy+tile.shape[0], dx:dx+tile.shape[1]]
                    residual = np.abs(tile.astype(np.int16) - best.astype(np.int16))
                    if np.quantile(residual, .85) > 55:
                        local_change = True
    if len(scores) < 8 or len(center_scores) < 3:
        return None
    return float(np.median(scores)), float(np.quantile(center_scores, .12)), float(color), local_change


def _in_frame_box(value):
    box = _box(value)
    if box is None:
        return None
    x, y, width, height = box
    return tuple(box) if 0 <= x <= 1 - width and 0 <= y <= 1 - height else None


def _mapped_face_is_unique(box, expected, others, source_shape, target_shape, matrix):
    x, y = _center(box)
    source_height, source_width = source_shape
    target_height, target_width = target_shape
    px, py = matrix[:, :2] @ (x * source_width, y * source_height) + matrix[:, 2]
    x, y = px / target_width, py / target_height
    containing = [face for face in others
                  if face[0] <= x <= face[0] + face[2] and face[1] <= y <= face[1] + face[3]]
    return containing == [expected]


def _verify_missing_body_pair(a, b, style) -> bool:
    """Verify the observed faces and single body in shared source coordinates."""
    if style not in STYLES:
        return False

    bodies = [r.quality_evidence.get("variant_observation", {}).get("people", ()) for r in (a, b)]
    if not all(isinstance(people, (list, tuple)) for people in bodies) or sorted(map(len, bodies)) != [0, 1]:
        return False
    if bodies[0]:
        a, b = b, a
        bodies.reverse()
    observation = bodies[1][0]
    body_box = _in_frame_box(observation.get("region")) if isinstance(observation, dict) else None
    if body_box is None:
        return False

    faces = []
    for record in (a, b):
        observations = record.face_evidence.get("face_observations", ())
        if not isinstance(observations, (list, tuple)) or len(observations) != record.face_count:
            return False
        boxes = [_in_frame_box(face.get("face_region")) if isinstance(face, dict) else None
                 for face in observations]
        if any(box is None for box in boxes):
            return False
        faces.append(boxes)
    left_faces, right_faces = faces
    pairs = _matched(left_faces, right_faces, _center)
    if len(pairs) != len(left_faces) or len(pairs) != len(right_faces) or len(pairs) < 2:
        return False

    try:
        if _face_change(a, b, style) is not None:
            return False
        left, right = _preview(a), _preview(b)
        if left is None or right is None:
            return False
        geometry = verify_pair_geometry(left, right, {"allow_sift": False})
        if geometry["status"] != "VERIFIED":
            return False

        # The helper maps left to right at these bounded upright preview sizes.
        left_shape, right_shape = geometry["preview_left_shape"], geometry["preview_right_shape"]
        matrix = np.asarray(geometry["transform"], dtype=np.float64)
        inverse = cv2.invertAffineTransform(matrix)
        for first, second in pairs:
            if (not _mapped_face_is_unique(first, second, right_faces, left_shape, right_shape, matrix)
                    or not _mapped_face_is_unique(second, first, left_faces, right_shape, left_shape, inverse)):
                return False

        left = cv2.resize(left, left_shape[::-1], interpolation=cv2.INTER_AREA)
        right = cv2.resize(right, right_shape[::-1], interpolation=cv2.INTER_AREA)
        aligned = cv2.warpAffine(left, matrix, right_shape[::-1])
        support = cv2.warpAffine(np.ones(left_shape, dtype=np.float32), matrix,
                                 right_shape[::-1]) >= 1.0 - 1e-6
        height, width = right_shape
        # Use the identical coordinates in both images, including for the body
        # whose detector box exists only in the reference image on the right.
        for box in [second for _, second in pairs] + [body_box]:
            x, y, box_width, box_height = box
            bounds = np.s_[round(y * height):round((y + box_height) * height),
                           round(x * width):round((x + box_width) * width)]
            if not support[bounds].all():
                return False
            metrics = _compare_regions(aligned, right, (box, box))
            if metrics is None or not (metrics[0] >= .89 and metrics[1] <= 24):
                return False

        _, radius, median_min, low_min = STYLES[style]
        agreement = _image_agreement(aligned, right, radius, support=support)
    except cv2.error:
        return False
    if agreement is None:
        return False
    median, low, color, local_change = agreement
    return median >= median_min and low >= low_min and color <= 24 and not local_change


def compare_moment(a, b, style, strict):
    if style not in STYLES or strict.basis == "source" or strict.basis == "source_conflict":
        return strict
    if strict.state == "VARIANT" and strict.region not in {"frame", "body"}:
        return strict
    if a.asset.companions or b.asset.companions or a.asset.root != b.asset.root:
        return strict
    max_gap, radius, median_min, low_min = STYLES[style]
    for r in (a,b):
        if (r.asset.timestamp_confidence not in {"EXIF","PROVIDED"} or not isfinite(r.asset.captured_at)
                or r.asset.captured_at <= 0 or r.quality_evidence.get("source_requires_reanalysis")
                or r.asset.pair_conflict or "PAIR_CONFLICT" in r.decision.issues
                or "METRICS_CACHE_STALE_REANALYZE" in r.diagnostics):
            return strict
    if abs(a.asset.captured_at - b.asset.captured_at) > max_gap:
        return strict
    finding = _face_change(a,b,style) or _body_change(a,b,style)
    if finding:
        return finding
    if strict.state == "CONFIRMED":
        return strict
    if not any(_bodies(r) or _faces(r) for r in (a,b)):
        # Objects, text and landscapes retain the full-source detail gate.
        return strict
    metrics = compare_sources(a, b, _read_preview, _image_agreement, radius)
    if metrics is None:
        return strict
    med, low, color, local_change = metrics
    if local_change:
        return PairFinding("REVIEW", "So vùng thay đổi trên chủ thể để chọn giữ thêm cử chỉ này.", "body",
                           basis="action_conflict" if med >= .90 and low >= .70 else "landmarks")
    if strict.state == "VARIANT" and strict.region == "body":
        # Reconsider a single noisy joint only when the whole subject and its
        # surroundings independently exhibit unusually close correspondence.
        median_min, low_min = max(.94, median_min), max(.85, low_min)
    if med >= median_min and low >= low_min and color <= 24:
        return PairFinding("MOMENT", "Khung liền nhau có chủ thể, hành động và bố cục tương ứng.",
                           basis="verified_source_tiles")
    return strict
