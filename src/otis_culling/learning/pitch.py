"""Fit one down-pitch cutoff from explicit face-specific human labels."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

import numpy as np

DEFAULT_PITCH = 15.
MIN_CORRECTIONS = 30


def measured_pitch(face):
    def valid(v):
        return type(v) in (int, float) and isfinite(v)
    pitch = face.get("pitch")
    eyes = face.get("left_ear"), face.get("right_ear")
    visibility = face.get("visibility") or {}
    blur = face.get("normalized_face_blur")
    if (not valid(pitch) or not -90 <= pitch <= 90 or
            face.get("validity") != "VALID" or face.get("significance") == "BACKGROUND" or
            face.get("face_width_px", 0) < 40 or face.get("eye_gaze") == "DOWN" or
            face.get("head_direction") == "SIDE" or not face.get("eye_crop_jpeg") or
            any(visibility.get(s) != "CLEAR" for s in ("left_eye", "right_eye")) or
            not all(valid(v) and 0 <= v <= 1 for v in eyes) or
            max(eyes) > 2.3 * max(.01, min(eyes)) or (valid(blur) and blur < .035)):
        return None
    return float(pitch)


@dataclass(frozen=True)
class PitchFit:
    count: int
    shoots: int
    threshold: float | None = None
    baseline_errors: int | None = None
    heldout_errors: int | None = None


def _best(x, y):
    # Ties prefer the closest half-degree to the reference threshold.
    options = np.arange(5., 40.5, .5)
    errors = ((x[:, None] >= options) != y[:, None]).sum(axis=0)
    return float(min(zip(errors, abs(options - DEFAULT_PITCH), options))[2])


def calibrate(rows, shared_files):
    from .studio_model import shoot_components

    # A correction applies to a particular face in a particular source.
    rows = list(rows)
    root = shoot_components([*shared_files, *((digest, shoot) for digest,_,shoot,_,_ in rows)])
    latest = {(digest, face): (root(shoot), pitch, down) for digest,face,shoot,pitch,down in rows}
    shoots = np.array([r[0] for r in latest.values()])
    unique = sorted(set(shoots))
    n = len(latest)
    abstain = PitchFit(n, len(unique))
    if n < MIN_CORRECTIONS or len(unique) < 2:
        return abstain
    x = np.array([r[1] for r in latest.values()])
    y = np.array([r[2] for r in latest.values()], dtype=bool)
    if len(np.unique(y)) < 2:
        return abstain
    default_errors = int(((x >= DEFAULT_PITCH) != y).sum())
    candidate = _best(x, y)
    if int(((x >= candidate) != y).sum()) >= default_errors:
        return abstain
    predicted = np.zeros(n, dtype=bool)
    for group in np.array_split(unique, min(5, len(unique))):
        test = np.isin(shoots, group)
        if len(np.unique(y[~test])) < 2:
            return abstain
        predicted[test] = x[test] >= _best(x[~test], y[~test])
    errors = int((predicted != y).sum())
    lift = (predicted == y).astype(float) - ((x >= DEFAULT_PITCH) == y).astype(float)
    valid = errors < default_errors and np.mean([lift[shoots == g].mean() for g in unique]) > 0.
    return PitchFit(n, len(unique), candidate if valid else None, default_errors, errors)
