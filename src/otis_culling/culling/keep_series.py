"""v11.15 series pass (plan 2026-12-09-otis-v11-15-series-dedupe, PD-03..PD-05, PD-10).

A series is a run of photos with the same people in the same scene, close in time and in
file order. Inside one series a moment keeps one photo and the series keeps at most a few.

Cues (every present cue must agree; a missing cue abstains):
  - file order (position among all photos of the run) and capture time;
  - headcount from the delivery roster;
  - face identity: cached SFace vectors only, never new inference;
  - clothing: torso colour of each person, paired one to one;
  - scene: DINO group embedding when present, else background colour with people masked.

Pixels come from the analysis thumbnail already in memory, else from the V10 preview the run
stored (read only). No source decode, no model, no DB write. Constants were calibrated by the
offline V2 simulation on Image\\1/2/3 (dup-sim-20261209) and are not settings.

v11.16 (plan 2026-12-09-otis-v11-16-pose-dedupe, PD-03..PD-07, PD-11) adds, for keep budget v6
only: pose groups inside a series (orientation, face size, DINO CLS of the subject crop from the
pinned shared model, computed lazily on CPU), the representative check against the previous kept
photo, and a read-only source decode when neither thumbnail nor preview exists. v5 is unchanged.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from math import isfinite
from time import perf_counter
from types import SimpleNamespace

import numpy as np

ROSTER_KEY = "delivery_roster_v9"
LOOK_SIDE = 128
BINS = 108                  # HSV 12 x 3 x 3

NAME_GAP = 12               # files apart that may still share a series ...
TIME_MAX_S = 240.0          # ... and never more than this many seconds apart
TIME_NEAR_S = 20.0          # within this the file-order limit does not apply
BG_MIN = 0.55               # background colour overlap for the same scene
BG_ANCHOR_MIN = 0.45        # overlap with the first photo of the series (stops drift)
BG_MIN_AREA = 0.25          # below this background share the background cue is not trusted
CLOTH_MIN = 0.55            # worst per-person clothing overlap for the same people
FACE_DIFF = 0.40            # best SFace match below this = a different person
DINO_SCENE = 0.85
MOMENT_DINO = 0.90
MOMENT_PHASH = 70
MOMENT_S = 4.0
CLOSE_UP_FILES = 3
LOOKBACK = 3                # members of a series compared with a new photo
OPEN_SERIES = 4             # recent series a new photo may join
SHORT_SPAN_S = 15.0         # a series this short keeps one photo
LONG_SERIES = 25            # a series with this many candidates keeps series_cap + 1
# v11.16 PD-11 (budget v6 only; calibrated by the 2026-12-09 simulation, not settings).
POSE_ZOOM = 1.5             # largest-face size ratio from which the shot size counts as changed
POSE_SUBJECT = 0.65         # subject-crop DINO CLS cosine below this = another pose
POSE_ANCHOR_SLACK = 0.10    # the first photo of a pose group may sit this far below POSE_SUBJECT
POSE_OPEN = 4               # recent pose groups a photo may join
POSE_LOOKBACK = 3           # last members of a pose group compared with a new photo
REP_PHASH = 40              # representative check: near-identical by pHash ...
REP_DINO = 0.97             # ... or by the stored DINO group embedding
REP_FILES = 6               # only within this many files ...
REP_SECONDS = 10.0          # ... and seconds
REP_LOOKBACK = 3            # previous kept photos compared
SUBJECT_SIDE = 224
PIXEL_SIDE = 450
# v11.17 PD-04: decor photos (no person/face box) compare whole-frame DINO CLS (budget v7, decor_layout).
DECOR_LAYOUT = 0.80         # whole-frame cosine below this = another layout; the group's first photo
                            # may sit POSE_ANCHOR_SLACK below it


@dataclass(frozen=True)
class Look:
    background: np.ndarray | None
    clothing: np.ndarray | None
    people: np.ndarray | None        # (persons, BINS), left to right


def roster(row):
    value = row.quality_evidence.get(ROSTER_KEY)
    return value if isinstance(value, dict) else {}


def _boxes(mapping):
    out = []
    for box in (mapping or {}).values():
        if (isinstance(box, (list, tuple)) and len(box) == 4
                and all(type(v) in (int, float) and isfinite(v) for v in box) and box[2] > 0 and box[3] > 0):
            out.append(tuple(float(v) for v in box))
    return out


def headcount(row):
    r = roster(row)
    return len(r.get("faces") or {}) + len(r.get("missing") or [])


def background_area(row):
    """Share of the frame left after the people (body boxes, head and torso under each face)."""
    r = roster(row)
    area = sum(w * h for _, _, w, h in _boxes(r.get("bodies")))
    area += sum(min(1.0, 2.8 * w) * max(0.0, 1 - y) for _, y, w, _ in _boxes(r.get("faces")))
    return max(0.0, 1 - area)


def _hist(hsv, mask):
    if mask.sum() < 30:
        return None
    h, s, v = (hsv[..., i][mask].astype(int) for i in range(3))
    idx = (h * 12 // 256) * 9 + np.minimum(s * 3 // 256, 2) * 3 + np.minimum(v * 3 // 256, 2)
    out = np.bincount(idx, minlength=BINS).astype(np.float32)
    return out / out.sum()


def _fill(mask, x0, y0, x1, y1):
    H, W = mask.shape
    mask[max(0, int(y0 * H)):max(0, min(H, int(y1 * H) + 1)), max(0, int(x0 * W)):max(0, min(W, int(x1 * W) + 1))] = True


def look_from_rgb(row, rgb):
    """Colour cues from an oriented RGB preview; roster boxes are x, y, w, h in that frame."""
    from PIL import Image
    image = Image.fromarray(np.ascontiguousarray(rgb, dtype=np.uint8), "RGB")
    image.thumbnail((LOOK_SIDE, LOOK_SIDE))
    hsv = np.asarray(image.convert("HSV"))
    H, W = hsv.shape[:2]
    r = roster(row)
    faces, bodies = _boxes(r.get("faces")), _boxes(r.get("bodies"))
    people = np.zeros((H, W), bool)
    clothing = np.zeros((H, W), bool)
    for x, y, w, h in bodies:
        _fill(people, x, y, x + w, y + h)
        _fill(clothing, x + 0.15 * w, y + 0.15 * h, x + 0.85 * w, y + 0.7 * h)
    for x, y, w, h in faces:
        _fill(people, x - 0.9 * w, y - 0.4 * h, x + 1.9 * w, 1.0)
        _fill(clothing, x - 0.6 * w, y + 1.2 * h, x + 1.6 * w, y + 4.7 * h)
    persons = []
    for x, y, w, h in sorted(faces, key=lambda b: b[0]):
        torso = np.zeros((H, W), bool)
        _fill(torso, x - 0.4 * w, y + 1.3 * h, x + 1.4 * w, y + 3.6 * h)
        hist = _hist(hsv, torso)
        persons.append(hist if hist is not None else np.zeros(BINS, np.float32))
    return Look(_hist(hsv, ~people), _hist(hsv, clothing),
                np.asarray(persons, np.float32) if persons else None)


class Pixels:
    """Oriented RGB of at most PIXEL_SIDE: the in-memory thumbnail, else the stored V10 preview (read
    only), else, only when ``source_fallback`` (budget v6, PD-07), the source file decoded read only."""

    def __init__(self, connection, source_fallback=False):
        self.connection = connection
        self.source_fallback = source_fallback
        self.store = None

    def fetch(self, row):
        from .shoot_evidence_v2 import _thumbnail
        png = getattr(row, "thumbnail_png", None)
        source = "look_thumbnail"
        if not png:
            if self.store is None and self.connection is not None:
                from ..storage.v10_preview_store import V10PreviewStore
                self.store = V10PreviewStore(self.connection, create=False)
            if self.store is not None:
                from ..storage.v10_preview_store import preview_key
                try:
                    png = self.store.get(preview_key(row))
                except Exception:
                    png = None
            source = "look_preview"
        rgb = None
        if png:
            try:
                rgb = _thumbnail(SimpleNamespace(thumbnail_png=png))
            except Exception:
                rgb = None
        if rgb is None and self.source_fallback:
            from ..analysis import load_rgb
            try:
                rgb, source = load_rgb(row.asset.path, PIXEL_SIDE), "look_source"
            except Exception:
                rgb = None
        return rgb, source

    def rgb(self, row):
        return self.fetch(row)[0]


def collect_looks(rows, connection, should_cancel=None, *, source_fallback=False, pixels=None):
    """{id(row): Look} from Pixels; v5 calls it without the source fallback (unchanged behaviour)."""
    from .lean_retrieval_v10 import check
    pixels = pixels or Pixels(connection, source_fallback)
    looks, stats = {}, Counter()
    start = perf_counter()
    for row in rows:
        check(should_cancel)
        rgb, source = pixels.fetch(row)
        if rgb is None:
            stats["look_missing"] += 1
            continue
        try:
            looks[id(row)] = look_from_rgb(row, rgb)
            stats[source] += 1
        except Exception:
            stats["look_missing"] += 1
    stats["look_ms"] = round((perf_counter() - start) * 1000, 2)
    return looks, stats


def collect_faces(rows, connection, should_cancel=None):
    """PD-05: cached SFace vectors for 1-2 face frames; IdentityRun cached_only, never inference."""
    from .lean_retrieval_v10 import check
    faces, stats = {}, Counter()
    if connection is None:
        return faces, stats
    from ..models.face_identity import IdentityRun
    identity = IdentityRun(SimpleNamespace(connection=connection), cached_only=True, should_cancel=should_cancel)
    for row in rows:
        check(should_cancel)
        ids = list(roster(row).get("faces") or {})
        if not 1 <= len(ids) <= 2:
            continue
        stats["identity_frames"] += 1
        try:
            got = identity.collect(row, requested_face_ids=ids) or {}
        except Exception:
            got = {}
        vectors = []
        for fid in ids:
            v = got.get(fid)
            if v is not None:
                v = np.asarray(v, np.float32).ravel()
                n = float(np.linalg.norm(v))
                if n > 1e-9:
                    vectors.append(v / n)
        if vectors:
            faces[id(row)] = np.asarray(vectors)
            stats["identity_cache_hits"] += 1
        else:
            stats["identity_missing"] += 1
    return faces, stats


def _dino(row):
    value = row.quality_evidence.get("group_embedding")
    if not isinstance(value, dict) or len(value) != 1:
        return None
    (key, vector), = value.items()
    try:
        a = np.asarray(vector, np.float32).ravel()
    except (TypeError, ValueError):
        return None
    n = float(np.linalg.norm(a)) if a.size else 0.0
    return (key, a / n) if n > 1e-9 and np.isfinite(n) else None


def _overlap(a, b):
    return None if a is None or b is None else float(np.minimum(a, b).sum())


class Cues:
    def __init__(self, records, looks=None, faces=None):
        from .keep_budget import _seconds
        self.looks = looks or {}
        self.faces = faces or {}
        self.seconds = _seconds
        self.position = {id(r): i for i, r in enumerate(sorted(records, key=lambda r: (r.asset.path.name, r.asset.asset_id)))}
        self.dinos = {}
        self.areas = {}
        self.hashes = {}

    def time(self, row):
        return self.seconds(row)

    def area(self, row):
        if id(row) not in self.areas:
            self.areas[id(row)] = background_area(row)
        return self.areas[id(row)]

    def dino(self, a, b):
        for row in (a, b):
            if id(row) not in self.dinos:
                self.dinos[id(row)] = _dino(row)
        x, y = self.dinos[id(a)], self.dinos[id(b)]
        return None if x is None or y is None or x[0] != y[0] or x[1].shape != y[1].shape else float(x[1] @ y[1])

    def phash(self, a, b):
        from .keep_budget import _hash_distance
        return _hash_distance(a, b, self.hashes)

    def background(self, a, b):
        la, lb = self.looks.get(id(a)), self.looks.get(id(b))
        return None if la is None or lb is None else _overlap(la.background, lb.background)

    def trusted(self, a, b):
        return min(self.area(a), self.area(b)) >= BG_MIN_AREA

    def people(self, a, b):
        """Worst per-person clothing overlap, each person paired once; None when unknown."""
        la, lb = self.looks.get(id(a)), self.looks.get(id(b))
        if la is None or lb is None:
            return None
        A, B = la.people, lb.people
        if A is None or B is None or not len(A) or not len(B):
            return _overlap(la.clothing, lb.clothing)
        M = np.minimum(A[:, None, :], B[None, :, :]).sum(-1)
        if M.shape[0] > M.shape[1]:
            M = M.T
        used, best = set(), []
        for r in np.argsort(-M.max(axis=1), kind="stable"):
            k = max((k for k in range(M.shape[1]) if k not in used), key=lambda k: M[r, k])
            used.add(k)
            best.append(float(M[r, k]))
        best.sort()
        if len(best) >= 5:
            best = best[1:]          # one face flickering in a big group
        return best[0]

    def different_person(self, a, b):
        fa, fb = self.faces.get(id(a)), self.faces.get(id(b))
        if fa is None or fb is None or fa.shape[1] != fb.shape[1]:
            return False
        return float((fa @ fb.T).max(axis=1).min()) < FACE_DIFF


def counts_match(a, b):
    if a == b:
        return True
    if min(a, b) <= 2:
        return False
    return abs(a - b) <= max(1, round(0.25 * max(a, b)))


def same_series(c, a, b):
    """``a`` comes before ``b``. Every present cue must agree; missing cues abstain."""
    ta, tb = c.time(a), c.time(b)
    dt = abs(tb - ta) if ta is not None and tb is not None else None
    dn = abs(c.position[id(b)] - c.position[id(a)])
    if dt is not None and dt > TIME_MAX_S:
        return False
    near = dt is not None and dt <= TIME_NEAR_S
    if not (near or dn <= NAME_GAP):
        return False
    na, nb = headcount(a), headcount(b)
    if not counts_match(na, nb):
        return False
    if na and nb:
        if c.different_person(a, b):
            return False
        cloth = c.people(a, b)
        if cloth is not None and cloth < CLOTH_MIN:
            return False
    d = c.dino(a, b)
    if d is not None and d >= DINO_SCENE:
        return True
    bg = c.background(a, b)
    if bg is not None and c.trusted(a, b):
        return bg >= BG_MIN
    # Close-up or no colour: only very close photos of the same people.
    return near or dn <= CLOSE_UP_FILES


def same_moment(c, a, b):
    ta, tb = c.time(a), c.time(b)
    if ta is not None and tb is not None and abs(tb - ta) <= MOMENT_S:
        return True
    d = c.dino(a, b)
    if d is not None and d >= MOMENT_DINO:
        return True
    h = c.phash(a, b)
    return h is not None and h <= MOMENT_PHASH


def build_series(c, rows, should_cancel=None):
    """Bounded single pass in file order: a photo joins one of the OPEN_SERIES recent series."""
    from .lean_retrieval_v10 import check
    series = []
    for row in sorted(rows, key=lambda r: c.position[id(r)]):
        check(should_cancel)
        for members in reversed(series[-OPEN_SERIES:]):
            if not any(same_series(c, m, row) for m in members[-LOOKBACK:]):
                continue
            bg = c.background(members[0], row)
            if bg is not None and c.trusted(members[0], row) and bg < BG_ANCHOR_MIN:
                continue
            members.append(row)
            break
        else:
            series.append([row])
    return series


def series_allowance(c, members, cap):
    times = [t for t in (c.time(r) for r in members) if t is not None]
    if not times or max(times) - min(times) <= SHORT_SPAN_S:
        return 1
    return cap + 1 if len(members) >= LONG_SERIES else cap


def select_series(c, members, fixed_ids, ranked, cap):
    """Yield (row, role, cause, anchor) for the free members; fixed members stay kept and count."""
    allowance = series_allowance(c, members, cap)
    kept = [r for r in members if id(r) in fixed_ids]
    own = [r for r in members if id(r) not in fixed_ids]
    for row in (ranked(own) if own else []):
        moment = next((k for k in kept if same_moment(c, k, row)), None)
        if moment is not None:
            yield row, "reserve", "MOMENT", moment
        elif len(kept) >= allowance:
            yield row, "reserve", "SERIES", kept[0]
        else:
            kept.append(row)
            yield row, "keep", None, None


# --- v11.16 keep budget v6: pose groups and the representative check ------------------------------

def frame(row):
    """(orientation "L"/"P" or None, largest face height as a share of the long side or None)."""
    v = row.quality_evidence.get("variant_observation") or {}
    size = v.get("size")
    W, H = (size if isinstance(size, (list, tuple)) and len(size) == 2
            else (getattr(row.asset, "width", None), getattr(row.asset, "height", None)))
    if not (isinstance(W, (int, float)) and isinstance(H, (int, float)) and W > 0 and H > 0):
        return None, None
    faces = _boxes(roster(row).get("faces"))
    return ("L" if W > H else "P"), (max(h for _, _, _, h in faces) * H / max(W, H) if faces else None)


def subject_box(row):
    """Union of body boxes and faces widened to head + torso, as (x0, y0, x1, y1) in the frame."""
    r = roster(row)
    boxes = list(_boxes(r.get("bodies")))
    boxes += [(x - 1.5 * w, y - 0.5 * h, 4 * w, 8 * h) for x, y, w, h in _boxes(r.get("faces"))]
    if not boxes:
        return None
    x0, y0 = max(0.0, min(b[0] for b in boxes)), max(0.0, min(b[1] for b in boxes))
    x1, y1 = min(1.0, max(b[0] + b[2] for b in boxes)), min(1.0, max(b[1] + b[3] for b in boxes))
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def _open_dino():
    """The pinned shared DINOv2 model (D002/D009); raises when it is missing or its hash differs."""
    from ..models.pilot_assets import pilot_path, verified_pilot_file
    from ..performance.session_factory import make_session
    path = pilot_path("dino")
    if not verified_pilot_file(path, "dino"):
        raise RuntimeError("MODEL_UNAVAILABLE:dino")
    return make_session(str(path), "dino")


def _subject_cls(session, rgb, box):
    from PIL import Image
    H, W = rgb.shape[:2]
    x0, y0, x1, y1 = box
    left, top = int(x0 * W), int(y0 * H)
    crop = Image.fromarray(np.ascontiguousarray(rgb, dtype=np.uint8), "RGB").crop(
        (left, top, max(left + 2, int(x1 * W)), max(top + 2, int(y1 * H))))
    a = np.asarray(crop.resize((SUBJECT_SIDE, SUBJECT_SIDE), Image.Resampling.BOX), np.float32) / 255.0
    a = (a - np.asarray((.485, .456, .406), np.float32)) / np.asarray((.229, .224, .225), np.float32)
    y, = session.run(["last_hidden_state"], {"pixel_values": np.ascontiguousarray(a.transpose(2, 0, 1)[None])})
    v = np.asarray(y[0, 0], np.float32)
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-9 else None


class SubjectEncoder:
    """PD-04: DINO CLS of the subject crop, lazily, one CPU session per run, cached per row."""

    def __init__(self, pixels, should_cancel=None):
        self.pixels = pixels
        self.should_cancel = should_cancel
        self.session = None
        self.unavailable = False
        self.cache = {}
        self.stats = Counter()

    def vector(self, row):
        from .lean_retrieval_v10 import check
        if id(row) in self.cache:
            return self.cache[id(row)]
        check(self.should_cancel)
        start = perf_counter()
        value, box = None, subject_box(row)
        if box is not None and not self.unavailable:
            if self.session is None:
                try:
                    self.session = _open_dino()
                except Exception:
                    self.unavailable = True
            if self.session is not None:
                try:
                    rgb = self.pixels.rgb(row)
                    value = None if rgb is None else _subject_cls(self.session, rgb, box)
                except Exception:
                    value = None
        self.stats["subject_encoded" if value is not None else "subject_missing"] += 1
        self.stats["subject_ms"] += (perf_counter() - start) * 1000
        self.cache[id(row)] = value
        return value

    def layout(self, row):
        """v11.17 PD-05: DINO CLS of the whole frame, for decor photos; lazy, cached, cancellable."""
        from .lean_retrieval_v10 import check
        key = ("layout", id(row))
        if key in self.cache:
            return self.cache[key]
        check(self.should_cancel)
        start = perf_counter()
        value = None
        if not self.unavailable:
            if self.session is None:
                try:
                    self.session = _open_dino()
                except Exception:
                    self.unavailable = True
            if self.session is not None:
                try:
                    rgb = self.pixels.rgb(row)
                    value = None if rgb is None else _subject_cls(self.session, rgb, (0.0, 0.0, 1.0, 1.0))
                except Exception:
                    value = None
        self.stats["layout_encoded" if value is not None else "layout_missing"] += 1
        self.stats["subject_ms"] += (perf_counter() - start) * 1000
        self.cache[key] = value
        return value


def pose_groups(c, members, encoder, keep_orientations, decor_layout=False):
    """PD-03: best-fit pose groups in file order; a missing cue abstains (never splits).
    v11.17 PD-04: with decor_layout, photos without people form their own groups by whole-frame layout."""
    def decor(row):
        return decor_layout and subject_box(row) is None

    def sim(a, b):
        get = encoder.layout if decor(a) else encoder.vector
        x, y = get(a), get(b)
        return None if x is None or y is None else float(x @ y)

    def framing(a, b):
        (oa, fa), (ob, fb) = frame(a), frame(b)
        if keep_orientations and oa and ob and oa != ob:
            return False
        return not (fa and fb and max(fa, fb) / min(fa, fb) >= POSE_ZOOM)

    def fits(group, row):
        if decor(group[0]) != decor(row):
            return None
        if not (framing(group[0], row) and framing(group[-1], row)):
            return None
        sims = [s for s in (sim(m, row) for m in group[-POSE_LOOKBACK:]) if s is not None]
        if not sims:
            return 0.0
        anchor = sim(group[0], row)
        floor = DECOR_LAYOUT if decor(row) else POSE_SUBJECT
        if max(sims) < floor or (anchor is not None and anchor < floor - POSE_ANCHOR_SLACK):
            return None
        return max(sims)

    groups = []
    for row in sorted(members, key=lambda r: c.position[id(r)]):
        scored = [(f, g) for g in groups[-POSE_OPEN:] for f in (fits(g, row),) if f is not None]
        if scored:
            max(scored, key=lambda t: t[0])[1].append(row)
        else:
            groups.append([row])
    return groups


def select_pose(c, members, groups, fixed_ids, ranked, pose_cap, moment_scope):
    """PD-05: yield (row, role, cause, anchor, pose_index) for the free members of one series."""
    from .variants import protects_action
    index = {id(r): gi for gi, g in enumerate(groups) for r in g}
    by_group = {gi: [r for r in g if id(r) in fixed_ids] for gi, g in enumerate(groups)}
    series_kept = [r for r in members if id(r) in fixed_ids]
    own = [r for r in members if id(r) not in fixed_ids]
    for row in (ranked(own) if own else []):
        gi = index[id(row)]
        pool = series_kept if moment_scope == "series" else by_group[gi]
        def compatible(k):
            if getattr(c, "protect_framing", False) and (framing_conflict(k, row)
                    or headcount(k) != headcount(row) or c.different_person(k, row)
                    or c.different_person(row, k)):
                return False
            return not protects_action(k, row)

        moment = next((k for k in pool if same_moment(c, k, row) and compatible(k)), None)
        if moment is not None:
            yield row, "reserve", "MOMENT", moment, gi
        elif len(by_group[gi]) >= pose_cap and compatible(by_group[gi][0]):
            yield row, "reserve", "POSE", by_group[gi][0], gi
        else:
            by_group[gi].append(row)
            series_kept.append(row)
            yield row, "keep", None, None, gi


def near_identical(c, a, b):
    dn = abs(c.position[id(b)] - c.position[id(a)])
    ta, tb = c.time(a), c.time(b)
    if dn > REP_FILES or (ta is not None and tb is not None and abs(tb - ta) > REP_SECONDS):
        return False
    h, d = c.phash(a, b), c.dino(a, b)
    if not ((h is not None and h <= REP_PHASH) or (d is not None and d >= REP_DINO)):
        return False
    from .variants import protects_action
    return not protects_action(a, b)


def representative_check(c, kept, fixed_ids, group_of, ranked):
    """PD-06: each kept photo against the previous kept ones; returns [(loser, replacement|None, winner)].
    A fixed (protected/table) photo never loses; the loser's pose group offers a replacement that is
    not near-identical to any kept photo."""
    order = sorted(kept, key=lambda r: c.position[id(r)])
    alive = {id(r): r for r in order}
    out = []
    for i, b in enumerate(order):
        if id(b) not in alive:
            continue
        prev = [a for a in order[max(0, i - REP_LOOKBACK):i] if id(a) in alive and near_identical(c, a, b)]
        if not prev:
            continue
        a = prev[-1]
        if id(a) in fixed_ids and id(b) in fixed_ids:
            continue
        win, lose = (a, b) if ranked([a, b])[0] is a else (b, a)
        if id(lose) in fixed_ids:
            win, lose = lose, win
        del alive[id(lose)]
        spare = [r for r in group_of(lose) if r is not lose and id(r) not in alive and id(r) not in fixed_ids]
        replacement = next((r for r in (ranked(spare) if spare else [])
                            if not any(near_identical(c, k, r) for k in alive.values())), None)
        if replacement is not None:
            alive[id(replacement)] = replacement
        out.append((lose, replacement, win))
    return out


def framing_conflict(a, b):
    (oa, fa), (ob, fb) = frame(a), frame(b)
    return bool((oa and ob and oa != ob) or (fa and fb and max(fa, fb) / min(fa, fb) >= POSE_ZOOM))


def verified_representatives(c, kept, fixed_ids, ranked, dependents, should_cancel):
    """Version 9: rank once, retain only live winners, check every nearby file.

    A winner is never demoted later. Do not automatically fill the vacancy
    from the same pose. Existing reserves must also match the new winner.
    """
    from .lean_retrieval_v10 import check
    from .variants import compare_variants
    from ..diagnostics import timing

    def direct(a, b):
        if (not near_identical(c, a, b) or framing_conflict(a, b)
                or headcount(a) != headcount(b) or c.different_person(a, b)
                or c.different_person(b, a)):
            return False
        timing.perf_count("representative_verifications")
        return compare_variants(a, b).state == "CONFIRMED"

    winners = {c.position[id(r)]: r for r in kept if id(r) in fixed_ids}
    free = [r for r in kept if id(r) not in fixed_ids]
    out = []
    for row in (ranked(free) if free else []):
        check(should_cancel)
        pos = c.position[id(row)]
        nearby = [winners[i] for i in range(pos - REP_FILES, pos + REP_FILES + 1)
                  if i in winners]
        for win in sorted(nearby, key=lambda r: abs(pos - c.position[id(r)])):
            if direct(win, row) and all(direct(win, dep) for dep in dependents.get(row.asset.asset_id, ())):
                out.append((row, None, win))
                break
        else:
            winners[pos] = row
    return out
