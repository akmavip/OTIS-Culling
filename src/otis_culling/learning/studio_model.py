"""Local, versioned rescue and pair models validated on whole named shoots."""
from __future__ import annotations

from dataclasses import dataclass
from math import dist, isfinite, log1p
from statistics import median

import numpy as np


VERSION = 1
MIN_VOTES = 300
MIN_PER_CLASS = 60
MIN_SHOOTS = 3
OPEN_GAIN = .03
RETAIN_GAIN = .01

# First ten columns are the rescue model. None is imputed from training folds.
RESCUE_FEATURES = ("Trùng", "Mắt nhắm", "Mờ", "Hạng so với hạn mức",
                   "Số mặt nhắm", "Tỷ lệ mặt nhắm", "Độ mở mắt EAR",
                   "Điểm nhắm mắt", "Độ nét mặt", "Độ nét toàn khung")
PAIR_FEATURES = RESCUE_FEATURES + ("Nụ cười", "Góc cúi đầu", "Góc quay đầu",
                                  "Khoảng ngón cái–trỏ theo lòng bàn tay",
                                  "Khoảng hai cổ tay theo bề rộng vai")


def number(value):
    if type(value) in (float, int) and isfinite(value):
        return float(value)
    return None


def _hand_features(photo):
    obs = photo.get("quality_evidence", {}).get("variant_observation", {})
    if obs.get("status") != "MEASURED":
        return None, None
    fingers, wrists = [], []
    faces = photo.get("face_evidence", {}).get("face_observations", ())
    for person in obs.get("people", ()):
        index = person.get("face_index")
        if isinstance(index, int) and 0 <= index < len(faces) and faces[index].get("significance") == "BACKGROUND":
            continue
        pose = person.get("pose", {})
        if "15" in pose and "16" in pose:
            wrists.append(dist(pose["15"], pose["16"]))
        for hand in person.get("hands", {}).values():
            shape = (hand or {}).get("shape", ())
            if len(shape) == 21:
                fingers.append(dist(shape[4], shape[8]))
    return median(fingers) if fingers else None, median(wrists) if wrists else None


def features(photo):
    decision = photo["decision"]
    issues = set(decision["issues"])
    faces = [face for face in photo.get("face_evidence", {}).get("face_observations", ())
             if face.get("validity") == "VALID" and face.get("significance") != "BACKGROUND"]
    def middle(key):
        values = [v for f in faces if (v := number(f.get(key))) is not None]
        return median(values) if values else None

    measured = [f for f in faces if f.get("eye_status") in ("OPEN", "CLOSED", "HEAD_DOWN")]
    closed = sum(f["eye_status"] == "CLOSED" for f in measured)
    # v3 keeps one per confirmed interchangeable set. Old quota policies do not
    # describe variants or singleton scenes and must not invent a relative rank.
    burst = photo.get("quality_evidence", {}).get("burst_v3", {})
    rank = number(decision.get("machine_rank"))
    if rank is None or not burst.get("set_id"):
        quota_position = None
    else:
        quota_position = rank - 1.
    sharpness = number(photo.get("sharpness"))
    return (float("DUPLICATE" in issues), float("EYES_CLOSED" in issues),
            float(bool(issues & {"BLUR", "BLUR_SUSPECTED_GLOBAL"})), quota_position,
            float(closed) if measured else None, closed / len(measured) if measured else None,
            middle("ear"), middle("blink_score"), middle("normalized_face_blur"),
            log1p(max(0., sharpness)) if sharpness is not None else None,
            middle("smile"), middle("pitch"), middle("yaw"), *_hand_features(photo))


def difference(left, right):
    return tuple(a - b if a is not None and b is not None else None
                 for a, b in zip(left, right, strict=True))


@dataclass(frozen=True)
class Vote:
    keys: tuple[str, ...]
    shoot: str
    values: tuple
    choice: bool
    baseline: bool


@dataclass
class Model:
    fill: np.ndarray
    center: np.ndarray
    scale: np.ndarray
    weights: np.ndarray
    intercept: float

    def logits(self, x):
        data = np.asarray(x, dtype=float)
        return ((np.where(np.isfinite(data), data, self.fill) - self.center) /
                self.scale) @ self.weights + self.intercept

    def probability(self, x):
        return float(1. / (1. + np.exp(-np.clip(self.logits(x), -40, 40))))

    def explain(self, x):
        values = np.asarray(x, dtype=float)
        contributions = (values - self.center) / self.scale * self.weights
        return [RESCUE_FEATURES[i] for i in np.argsort(-np.nan_to_num(contributions))
                if np.isfinite(contributions[i]) and contributions[i] > 1e-6][:2]


@dataclass
class Evaluation:
    count: int
    positive: int
    shoots: int
    gain: float | None = None
    model: Model | None = None

    @property
    def active(self):
        return self.model is not None


def _fit(x, y, paired):
    if paired:
        # Antisymmetric utility: P(A>B) = 1 - P(B>A). A missing measurement
        # on either side contributes no evidence in that dimension.
        fill = center = np.zeros(x.shape[1])
    else:
        fill = np.array([np.median(column[mask]) if (mask := np.isfinite(column)).any() else 0.
                         for column in x.T])
    clean = np.where(np.isfinite(x), x, fill)
    if not paired:
        center = clean.mean(axis=0)
    scale = np.sqrt(np.mean((clean - center) ** 2, axis=0))
    scale[scale < 1e-8] = 1.
    z = (clean - center) / scale
    if not paired:
        z = np.column_stack((z, np.ones(len(z))))
    w = np.zeros(z.shape[1])
    penalty = np.full(len(w), .03)
    if not paired:
        penalty[-1] = 1e-6
    # Regularized logistic Newton solve on small matrices.
    for _ in range(30):
        p = 1. / (1. + np.exp(-np.clip(z @ w, -40, 40)))
        grad = z.T @ (p - y) / len(y) + penalty * w
        hess = (z.T * (p * (1. - p))) @ z / len(y) + np.diag(penalty)
        step = np.linalg.solve(hess, grad)
        w -= step
        if np.max(np.abs(step)) < 1e-6:
            break
    return Model(fill, center, scale, w if paired else w[:-1], 0. if paired else float(w[-1]))


def shoot_components(shared_files):
    # Deduplicate across copied/renamed roots, and put shoots with shared
    # content in the same validation fold even when their labels differ.
    parent = {}
    def root(s):
        parent.setdefault(s, s)
        while parent[s] != s:
            parent[s] = parent[parent[s]]
            s = parent[s]
        return s

    first_shoot = {}
    for digest, shoot in shared_files:
        first = first_shoot.setdefault(digest, shoot)
        a, b = root(first), root(shoot)
        if a != b:
            parent[max(a, b)] = min(a, b)

    return root


def evaluate(votes, *, paired=False, previously_active=False, shared_files=()):
    from itertools import chain

    votes = [v for v in votes if v.shoot]
    root = shoot_components(chain(shared_files, ((key, v.shoot) for v in votes for key in v.keys)))
    latest = {}
    for vote in votes:
        latest[vote.keys] = vote
    rows = list(latest.values())
    groups = np.array([root(r.shoot) for r in rows])
    unique = sorted(set(groups))
    y = np.array([r.choice for r in rows], dtype=float)
    report = Evaluation(len(rows), int(y.sum()), len(unique))
    if (len(rows) < MIN_VOTES or len(unique) < MIN_SHOOTS or
            (not paired and min(report.positive, len(rows) - report.positive) < MIN_PER_CLASS)):
        return report
    x = np.array([r.values for r in rows], dtype=float)
    baseline = np.array([r.baseline for r in rows])
    # At most five grouped folds. Score shoots equally so one huge album
    # cannot dominate the promotion threshold.
    lifts = []
    for partition in np.array_split(unique, min(5, len(unique))):
        test = np.isin(groups, partition)
        if not paired and len(np.unique(y[~test])) < 2:
            return report
        fit = _fit(x[~test], y[~test], paired)
        scores = fit.logits(x[test])
        pred = np.where(np.abs(scores) <= 1e-10, baseline[test], scores >= 0)
        delta = (pred == y[test]).astype(float) - (baseline[test] == y[test]).astype(float)
        lifts.extend(delta[groups[test] == shoot].mean() for shoot in partition)
    report.gain = float(np.mean(lifts))
    if report.gain + 1e-12 >= (RETAIN_GAIN if previously_active else OPEN_GAIN):
        report.model = _fit(x, y, paired)
    return report
