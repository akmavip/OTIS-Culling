"""Pairwise evidence for deciding whether two frames can replace each other."""
from __future__ import annotations

from base64 import b64decode
from dataclasses import dataclass
from math import isfinite
import numpy as np


@dataclass(frozen=True)
class PairFinding:
    state: str
    reason: str
    region: str = "frame"
    person: int | None = None
    basis: str = "landmarks"


def family_digest(record):
    """Different originals behind identical JPEG previews are not exact copies."""
    members = [record.asset.path, *record.asset.companions]
    values = []
    for path in members:
        digest = record.source_fingerprints.get(str(path), {}).get('sha256')
        if not isinstance(digest, str) or len(digest) != 64:
            return None
        values.append((path.suffix.lower(), digest))
    return tuple([values[0], *sorted(values[1:])])


def _vector_distance(a, b):
    if a is None or b is None:
        return None
    left, right = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if left.size == 0 or left.shape != right.shape or not np.isfinite(left).all() or not np.isfinite(right).all():
        return None
    return float(np.linalg.norm(left - right, axis=-1).max())


def _frame_distance(a, b):
    if a.get('size') != b.get('size') or not a.get('size'):
        return None
    try:
        left, right = (np.frombuffer(b64decode(x['frame'], validate=True), np.uint8).astype('int16') for x in (a, b))
    except (TypeError, ValueError, KeyError):
        return None
    if left.size != 32 * 32 * 4 or right.shape != left.shape:
        return None
    delta = np.abs(left - right).reshape(-1, 4)
    return float(delta.mean()), float(np.percentile(delta.max(axis=1), 99)), int(delta.max())


def _face(record, person):
    faces = record.face_evidence.get('face_observations', [])
    index = person.get('face_index')
    if isinstance(index, int) and 0 <= index < len(faces):
        return faces[index]
    return {}


def _identity(record, person):
    f = _face(record, person)
    return f.get('scene_person_id') if f.get('match_confidence') == 'HIGH' else None


def action_conflict(p, q):
    """A veto on replacement, not proof of the name of a gesture."""
    for side, elbow, wrist in (("left", "13", "15"), ("right", "14", "16")):
        states = [body.get("hand_state", {}).get(side) for body in (p, q)]
        if "ambiguous" in states or ("measured" in states and states[0] != states[1]):
            return side + "_unresolved"
        hands = [body.get("hands", {}).get(side, {}).get("shape") for body in (p, q)]
        delta = _vector_distance(*hands)
        if delta is not None and delta > .34:
            return side + "_hand"
        arm = [_vector_distance(p.get("pose", {}).get(j), q.get("pose", {}).get(j))
               for j in (elbow, wrist)]
        if all(d is not None and d > .60 for d in arm):
            return side + "_arm"
    return None


def protects_action(a, b):
    """Compare only positively associated people, independently of detector order."""
    groups = []
    for row in (a, b):
        people = row.quality_evidence.get("variant_observation", {}).get("people", ())
        group = {}
        for body in people:
            if "hand_state" not in body:
                continue
            face = _face(row, body)
            if face.get("significance") in {"BACKGROUND", "PICTURED"}:
                continue
            identity = _identity(row, body)
            if identity is None or identity in group:
                if body.get("hands") or "ambiguous" in body["hand_state"].values():
                    return True
                continue
            group[identity] = body
        groups.append(group)
    left, right = groups
    if left.keys() != right.keys():
        return True
    return any(action_conflict(left[key], right[key]) for key in left)


def _compare_people(a, b, people_a, people_b):
    if len(people_a) != len(people_b):
        return PairFinding('REVIEW', 'Số người dò được khác nhau. Kiểm tra người bị che hoặc vừa vào cảnh.', 'body')
    # Match by scene identity, never by detector order or left/right position.
    target = {_identity(b, p): p for p in people_b}
    if len({_identity(a, p) for p in people_a}) != len(people_a):
        return PairFinding('REVIEW', 'Hai khung thân có thể cùng trỏ vào một mặt.', 'face')
    uncertain = None
    for idx, p in enumerate(people_a):
        identity = _identity(a, p)
        if identity is None or len(target) != len(people_b) or identity not in target:
            return PairFinding('REVIEW', 'Chưa đối sánh chắc cùng người ở hai khung.', 'face', idx)
        q = target[identity]
        label = lambda text: f'Người {idx + 1} · {text}'
        checks = []
        # All coordinates use shoulder width and the shoulder midpoint as origin.
        joints = set(p.get('pose', ())) | set(q.get('pose', ()))
        required = {'11','12','13','14','15','16'}
        for side, joint in (("left", "15"), ("right", "16")):
            if all(person.get("hand_state", {}).get(side) == "outside" for person in (p, q)):
                required.discard(joint)
        if not required.issubset(joints):
            uncertain = PairFinding('REVIEW', label('chưa thấy đủ vai, khuỷu và cổ tay.'), 'body', idx)
        for j in sorted(joints):
            checks.append((_vector_distance(p.get('pose', {}).get(j), q.get('pose', {}).get(j)), .11, .26,
                           'body', 'dáng thân hoặc vị trí tay khác nhau.'))
        for side, name in [('left','tay trái'), ('right','tay phải')]:
            hand_p = p.get('hands', {}).get(side, {})
            hand_q = q.get('hands', {}).get(side, {})
            if not hand_p and not hand_q and all(
                    person.get("hand_state", {}).get(side) == "outside" for person in (p, q)):
                continue
            checks.append((_vector_distance(hand_p.get('shape'), hand_q.get('shape')), .15, .34,
                           side + '_hand', f'hình ngón {name} thay đổi.'))
        f, g = _face(a, p), _face(b, q)
        gazes = [face.get('eye_gaze') for face in (f,g)]
        if all(v in {'CAMERA','SIDE','DOWN'} for v in gazes) and gazes[0] != gazes[1]:
            return PairFinding('VARIANT', label('hướng nhìn khác nhau.'), 'face', idx)
        if (any(v not in {'CAMERA','SIDE','DOWN'} for v in gazes) or
                any(face.get('validity') != 'VALID' or any(face.get('visibility', {}).get(k) != 'CLEAR'
                    for k in ('left_eye','right_eye','mouth','nose')) for face in (f,g))):
            uncertain = PairFinding('REVIEW', label('hướng nhìn hoặc phần thấy được của khuôn mặt chưa rõ.'), 'face', idx)
        for key, same, different, description in [('smile', .10, .25, 'nụ cười thay đổi.'), ('squint', .12, .30, 'biểu cảm vùng mắt thay đổi.'),
                                                   ('left_ear', .035, .075, 'độ mở mắt trái thay đổi.'), ('right_ear', .035, .075, 'độ mở mắt phải thay đổi.'),
                                                   ('pitch', 4., 10., 'góc cúi đầu khác nhau.'), ('yaw', 5., 13., 'góc quay mặt khác nhau.')]:
            vals = (f.get(key), g.get(key))
            delta = abs(vals[0] - vals[1]) if all(isinstance(v, (int,float)) and isfinite(v) for v in vals) else None
            checks.append((delta, same, different, 'face', description))
        for delta, same, different, region, description in checks:
            if delta is not None and delta > different:
                return PairFinding('VARIANT', label(description), region, idx)
            if delta is None or delta > same:
                uncertain = PairFinding('REVIEW', label({'face':'chưa đủ bằng chứng vùng mặt.', 'body':'cần so dáng thân.',
                    'left_hand':'cần so rõ tay trái.', 'right_hand':'cần so rõ tay phải.'}[region]), region, idx)
    return uncertain


def compare_variants(a, b):
    digest = family_digest(a)
    if digest is not None and digest == family_digest(b):
        return PairFinding('CONFIRMED', 'Các tệp nguồn giống từng byte.', basis='source')
    has_companions = bool(a.asset.companions or b.asset.companions)
    primary_a = a.source_fingerprints.get(str(a.asset.path), {}).get('sha256')
    primary_b = b.source_fingerprints.get(str(b.asset.path), {}).get('sha256')
    mixed_family = 'Ảnh chính giống nhau nhưng tệp RAW hoặc tệp đi kèm khác nhau. Cần so bộ nguồn.'
    if has_companions and primary_a and primary_a == primary_b:
        return PairFinding('REVIEW', mixed_family, basis='source_conflict')
    from .pixel_identity import exact_primary_rasters
    identical = exact_primary_rasters(a, b)
    if identical is True:
        if has_companions:
            return PairFinding('REVIEW', mixed_family, basis='source_conflict')
        return PairFinding('CONFIRMED', 'Toàn bộ điểm ảnh ở độ phân giải gốc, hướng ảnh và cấu hình màu giống nhau.', basis='source')
    if identical is False:
        return PairFinding('REVIEW', 'Dữ liệu điểm ảnh giống nhau nhưng hình học, hướng ảnh hoặc cấu hình màu khác nhau.', basis='source_conflict')
    x = a.quality_evidence.get('variant_observation', {})
    y = b.quality_evidence.get('variant_observation', {})
    if not all(v.get('version') == 1 and v.get('status') == 'MEASURED' for v in (x,y)):
        return PairFinding('REVIEW', 'Chưa đủ dữ liệu thân và tay để xác nhận trùng.')
    people_x, people_y = x.get('people', []), y.get('people', [])
    if a.face_count > len(people_x) or b.face_count > len(people_y):
        return PairFinding('REVIEW', 'Có người chưa ghép được với khung thân.', 'body')
    if people_x or people_y:
        finding = _compare_people(a, b, people_x, people_y)
        if finding:
            return finding
    elif a.eye_status != 'NO_FACE' or b.eye_status != 'NO_FACE':
        return PairFinding('REVIEW', 'Chưa đủ bằng chứng xác nhận cảnh không người.')
    frame = _frame_distance(x, y)
    if frame is None:
        return PairFinding('REVIEW', 'Chưa so được bố cục và chi tiết chủ thể.')
    mean, tail, peak = frame
    if mean > 10 or tail > 45:
        return PairFinding('VARIANT', 'Bố cục hoặc chi tiết chủ thể thay đổi.')
    # In a scene without a located person no hand/face evidence can localize a change.
    limits = (4., 19., 42.) if people_x else (1.4, 6., 12.)
    if any(value > limit for value, limit in zip(frame, limits)):
        return PairFinding('REVIEW', 'Có thay đổi vùng ảnh cần so ở kích thước lớn.')
    if not people_x:
        from .source_detail import check_source_detail
        if check_source_detail(a, b) is not True:
            return PairFinding('REVIEW', 'Cần so chi tiết cục bộ trên ảnh nguồn trước khi thu gọn.')
    return PairFinding('CONFIRMED', 'Dáng, tay, mặt và bố cục tương ứng.' if people_x else 'Chi tiết và bố cục cảnh không người tương ứng.')
