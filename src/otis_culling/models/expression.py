"""Expression score from face blendshapes (spec 7.5)."""
from __future__ import annotations

from math import isfinite


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _get(face, key):
    value = face.get(key)
    return value if _number(value) else 0.0


def expression_score(face: dict) -> float | None:
    """E = smile + 0.3*cheek_squint - 0.8*max(0, jaw_open-0.3)*[smile<0.3] - 0.7*mouth_frown - 0.5*brow_down."""
    smile = face.get("smile")
    if not _number(smile):
        return None
    talking = 0.8 * max(0.0, _get(face, "jaw_open") - 0.3) if smile < 0.3 else 0.0
    return (smile + 0.3 * _get(face, "cheek_squint") - talking
            - 0.7 * _get(face, "mouth_frown") - 0.5 * _get(face, "brow_down"))


def group_expression(faces: list[dict]) -> float | None:
    """(sum + worst) / (count + 1): the weakest face counts twice."""
    scores = [s for s in (expression_score(f) for f in faces) if s is not None]
    if not scores:
        return None
    return (sum(scores) + min(scores)) / (len(scores) + 1)
