"""v11.12 posed-session budget (plan 2026-12-08-otis-v11-12-posed-session-budget, PD-02..PD-07, PD-12).

Long posed sessions (same one or two people, shot continuously in one place) keep only a
few photos per scene. Pure logic on stored evidence: roster v9, SFace vectors that the
caller collected through IdentityRun, and the stored DINO group embedding. No decode, no
model, no writes. Anything unknown abstains: UNKNOWN rosters, missing vectors and short
sessions are never trimmed.
"""
from __future__ import annotations

from math import isfinite

import numpy as np

MIN_POSED = 20
SESSION_GAP_S = 60.0
SCENE_GAP_S = 45.0
SCENE_DINO_MIN = 0.80
MATCH_WINDOW = 3
SESSION_CAP = 6
EXTRA_DINO_MAX = 0.85
FRAME_BANDS = (0.07, 0.15)
MEMBER_KINDS = ("SOLO", "DUO")
BREAK_KINDS = ("GROUP", "SCENE")


def roster(row):
    value = row.quality_evidence.get("delivery_roster_v9")
    return value if isinstance(value, dict) else {}


def _seconds(row):
    from .keep_budget import _seconds as seconds
    return seconds(row)


def _member_kind(row):
    r = roster(row)
    faces = r.get("faces")
    if (r.get("kind") in MEMBER_KINDS and not r.get("missing") and isinstance(faces, dict)
            and len(faces) == r.get("actual_count") == (1 if r.get("kind") == "SOLO" else 2)):
        return r["kind"]
    return None


def candidate_runs(records):
    """PD-12 prefilter without SFace: SOLO/DUO runs (gap <= 60 s), broken by GROUP/SCENE frames.

    UNKNOWN rosters and untimed photos are skipped: they never join, never break and are never trimmed.
    """
    rows = sorted((r for r in records if r.quality_evidence.get("policy_result") and _seconds(r) is not None),
                  key=lambda r: (_seconds(r), r.asset.path.name, r.asset.asset_id))
    runs, current = [], []
    for row in rows:
        if _member_kind(row):
            if current and _seconds(row) - _seconds(current[-1]) > SESSION_GAP_S:
                runs.append(current)
                current = []
            current.append(row)
        elif roster(row).get("kind") in BREAK_KINDS and current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return [run for run in runs if len(run) >= MIN_POSED]


def _has_vectors(row, vectors):
    faces = roster(row).get("faces") or {}
    own = vectors.get(row.asset.asset_id) or {}
    return bool(faces) and all(own.get(fid) is not None for fid in faces)


def _same_people(a, b, vectors):
    from ..models.delivery_roster import complete_match
    if _member_kind(a) != _member_kind(b):
        return False
    return complete_match(roster(a), roster(b), vectors[a.asset.asset_id], vectors[b.asset.asset_id]) is not None


def build_sessions(rows, vectors):
    """PD-03: join a frame when it matches all people of one of the last 3 members (gap <= 60 s).

    One non-matching frame is skipped; two consecutive non-matching frames that match each other
    open a new session. Frames without vectors are skipped. No linking across runs.
    """
    sessions, current, misses = [], [], []
    for row in rows:
        if not _member_kind(row) or not _has_vectors(row, vectors):
            continue
        if current and _seconds(row) - _seconds(current[-1]) > SESSION_GAP_S:
            sessions.append(current)
            current, misses = [], []
        if not current or any(_same_people(m, row, vectors) for m in current[-MATCH_WINDOW:]):
            current.append(row)
            misses = []
            continue
        misses.append(row)
        if len(misses) >= 2:
            if _same_people(misses[-2], misses[-1], vectors):
                sessions.append(current)
                current, misses = misses[-2:], []
            else:
                misses = misses[-1:]
    if current:
        sessions.append(current)
    return sessions


def _dino(row):
    value = row.quality_evidence.get("group_embedding")
    if not isinstance(value, dict) or len(value) != 1:
        return None
    (key, vector), = value.items()
    try:
        v = np.asarray(vector, dtype=np.float64).reshape(-1)
    except (TypeError, ValueError):
        return None
    norm = float(np.linalg.norm(v)) if v.size else 0.0
    if not v.size or not np.isfinite(v).all() or not isfinite(norm) or norm <= 1e-9:
        return None
    return key, v / norm


def _cosine(a, b):
    x, y = _dino(a), _dino(b)
    if x is None or y is None or x[0] != y[0] or x[1].shape != y[1].shape:
        return None
    return float(np.dot(x[1], y[1]))


def split_scenes(session):
    """PD-04: new scene after a 45 s gap or when DINO similarity to the previous frame drops below 0.80."""
    scenes, current = [], []
    for row in session:
        if current:
            gap = _seconds(row) - _seconds(current[-1])
            cos = _cosine(current[-1], row)
            if gap > SCENE_GAP_S or (cos is not None and cos < SCENE_DINO_MIN):
                scenes.append(current)
                current = []
        current.append(row)
    if current:
        scenes.append(current)
    return scenes


def _framing(row):
    heights = [box[3] for box in (roster(row).get("faces") or {}).values()
               if isinstance(box, (list, tuple)) and len(box) == 4 and type(box[3]) in (int, float)]
    if not heights:
        return None
    h = max(heights)
    return 0 if h < FRAME_BANDS[0] else 1 if h < FRAME_BANDS[1] else 2


def _distinct(row, kept):
    """A second look at the same scene: other framing band, or clearly different DINO view."""
    frame = _framing(row)
    if frame is not None and all(_framing(k) is not None and _framing(k) != frame for k in kept):
        return True
    cosines = [_cosine(row, k) for k in kept]
    return bool(cosines) and all(c is not None and c < EXTRA_DINO_MAX for c in cosines)


def select_session(session, settings, rank, caps, cap=SESSION_CAP):
    """PD-06/07: return [(reserved_row, anchor_row)] for one session; [] for short sessions.

    Per scene: protected keeps (manual, merge, table) are kept and count toward the scene;
    free keeps fill up to the cap for the session kind, plus at most one distinct extra.
    Per session: at most ``cap`` keeps (v11.14 setting, default SESSION_CAP); firsts of the largest
    scenes win, then extras.
    """
    if len(session) < MIN_POSED:
        return []
    from ..core import policy_disposition
    from .keep_budget import _protected, _ranked
    kind = _member_kind(session[0])
    base = max(int(caps.get(kind, 1)), 1)
    plans = []                        # (scene_size, start, protected, picks, others)
    for scene in split_scenes(session):
        keeps = [r for r in scene if policy_disposition(r.status, r.decision, r.quality_evidence)[0] == "keep"]
        if not keeps:
            continue
        protected = [r for r in _ranked([r for r in keeps if _protected(r)], settings, rank)] if any(
            _protected(r) for r in keeps) else []
        free = _ranked([r for r in keeps if not _protected(r)], settings, rank) if any(
            not _protected(r) for r in keeps) else []
        picks = []
        for row in free:
            if len(protected) + len(picks) >= base:
                break
            picks.append(row)
        rest = [r for r in free if r not in picks]
        extra = next((r for r in rest if _distinct(r, protected + picks)), None) if protected + picks else None
        if extra is not None:
            picks.append(extra)
        plans.append((len(scene), _seconds(scene[0]), protected, picks, [r for r in free if r not in picks]))
    budget = cap - sum(len(p[2]) for p in plans)
    order = sorted(plans, key=lambda p: (-p[0], p[1]))
    chosen = set()
    for depth in range(max((len(p[3]) for p in plans), default=0)):
        for plan in order:
            if depth < len(plan[3]) and budget > 0:
                chosen.add(id(plan[3][depth]))
                budget -= 1
    session_best = next((x for p in order for x in p[2] + [r for r in p[3] if id(r) in chosen]), None)
    reserved = []
    for _, _, protected, picks, others in plans:
        kept = protected + [r for r in picks if id(r) in chosen]
        anchor = kept[0] if kept else session_best
        for row in [r for r in picks if id(r) not in chosen] + others:
            reserved.append((row, anchor))
    return reserved
