"""Three independent closed-eye votes for one measured face."""
from __future__ import annotations

from math import isfinite

CLOSED_EAR = 0.16
BASELINE_RATIO = 0.60
BLINK_SCORE = 1.0
BLEND_BLINK = 0.5
MAX_YAW = 45.0


def _finite(value):
    return type(value) in (int, float) and isfinite(value)


def closed_votes(face: dict, minimum_eye_openness: float = 0.13) -> tuple[int, int]:
    """Return (votes for closed, votes with data). A vote without data is not counted."""
    votes = available = 0
    scores = (face.get("left_blink_score"), face.get("right_blink_score"))
    if all(_finite(v) for v in scores):
        available += 1
        votes += int(min(scores) >= BLINK_SCORE)
    ears = (face.get("left_ear"), face.get("right_ear"))
    if all(_finite(v) for v in ears):
        available += 1
        baseline = face.get("open_ear_baseline")
        threshold = CLOSED_EAR * minimum_eye_openness / 0.13
        closed = max(ears) < threshold or (_finite(baseline) and max(ears) < BASELINE_RATIO * baseline)
        votes += int(closed)
    blinks = (face.get("eye_blink_left"), face.get("eye_blink_right"))
    if all(_finite(v) for v in blinks):
        available += 1
        votes += int(min(blinks) >= BLEND_BLINK)
    return votes, available
