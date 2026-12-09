"""Tie-break clean confirmed bursts using measurements of the same principal subjects."""
import base64
from io import BytesIO
from math import isfinite
from statistics import mean

import numpy as np
from PIL import Image

from .moments import _box


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _subjects(record, *, allow_closed=False):
    eye_states = {"OPEN", "SQUINT_SMILE", "CLOSED"} if allow_closed else {"OPEN", "SQUINT_SMILE"}
    context = record.quality_evidence.get("subject_context", {})
    ids = set(context.get("face_ids") or ())
    if not ids or context.get("unmeasured_body_ids") or context.get("coordinated_motion"):
        return {}
    faces = [f for f in record.face_evidence.get("face_observations", ())
             if f.get("face_id") in ids]
    if len(faces) != len(ids) or {f["face_id"] for f in faces} != ids:
        return {}
    subjects = {}
    for face in faces:
        person = face.get("scene_person_id")
        if (not person or person in subjects or face.get("match_confidence") != "HIGH"
                or face.get("significance") not in {"SUBJECT", "PINNED"} or face.get("validity") != "VALID"
                or not _number(face.get("face_width_px")) or face["face_width_px"] < 40
                or face.get("eye_status") not in eye_states
                or any(face.get("visibility", {}).get(k) != "CLEAR" for k in ("left_eye", "right_eye", "mouth"))):
            return {}
        subjects[person] = face
    return subjects


def _eye_detail(face):
    encoded = face.get("eye_crop_jpeg")
    if not isinstance(encoded, str) or len(encoded) > 65536:
        return None
    try:
        with Image.open(BytesIO(base64.b64decode(encoded, validate=True)), formats=("JPEG",)) as image:
            if not (32 <= image.width <= 156 and 8 <= image.height <= 64):
                return None
            patch = np.asarray(image.convert("L").resize((40, 12), Image.Resampling.BILINEAR), dtype=float)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    return float(np.abs(np.diff(patch, axis=0)).mean() + np.abs(np.diff(patch, axis=1)).mean())


def _lighting(face):
    value = face.get("luma")
    if _number(value) and 0 <= value <= 1:
        return -max(.15 - value, value - .88, 0.)


def _framing(face):
    box = _box(face.get("face_region"))
    if box:
        x, y, w, h = box
        return int(min(x, y, 1-x-w, 1-y-h) >= .01)


def _smile(face):
    value = face.get("smile")
    if _number(value) and 0 <= value <= 1:
        # Small mouth activations occur even in neutral expressions.
        return max(0., value - .45)


def _tiers(rows, measure, tolerance):
    """Ignore unavailable measurements and differences smaller than the tolerance."""
    scores = {}
    for key, faces in rows.items():
        values = [measure(f) for f in faces.values()]
        if None in values:
            return {}
        scores[key] = mean(values)
    ordered = sorted(scores, key=scores.get, reverse=True)
    best = scores[ordered[0]]
    tier = 0
    ranks = {}
    for key in ordered:
        if best - scores[key] > tolerance:
            tier += 1
            best = scores[key]
        ranks[key] = tier
    return ranks


def portrait_preferences(members, *, allow_closed=False):
    rows = {r.asset.asset_id: _subjects(r, allow_closed=allow_closed) for r in members}
    first = next(iter(rows.values()), {})
    if not first or any(faces.keys() != first.keys() for faces in rows.values()):
        return {}
    # All subjects in a comparison must have the same type of evidence.
    # The existing whole-face metric is the fallback when eye crops are unavailable.
    expression = _tiers(rows, _smile, .10 / len(first))
    if len(set(expression.values())) == len(rows):
        return {key: (value,) for key, value in expression.items()}
    detail = {} if allow_closed else _tiers(rows, _eye_detail, 1.5)
    if not detail:
        detail = _tiers(rows, lambda face: face.get("normalized_face_blur")
                        if _number(face.get("normalized_face_blur")) else None, .04)
    lighting = _tiers(rows, _lighting, .03 / len(first))
    framing = _tiers(rows, _framing, 0)
    return {key: tuple(metric.get(key, 0) for metric in (expression, detail, lighting, framing)) for key in rows}
