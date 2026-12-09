"""Comparative portrait evidence used only to rank interchangeable frames."""
from collections import defaultdict
from math import isfinite
from statistics import median

from .moments import _box, _center, _matched, _region_metrics


def bilateral_blink_vote(face, settings):
    from ..face import _tau
    threshold = _tau(settings.eye_sensitivity)
    if (threshold is None or face.get("head_direction") != "FRONT" or face.get("eye_gaze") in {"SIDE","DOWN"}
            or face.get("validity") != "VALID" or (face.get("face_width_px") or 0) < 80):
        return False
    if any(face.get("visibility", {}).get(side) != "CLEAR" for side in ("left_eye","right_eye")):
        return False
    ears = (face.get("left_ear"), face.get("right_ear"))
    votes = (face.get("left_blink_score"), face.get("right_blink_score"))
    return (all(type(v) in (int,float) and isfinite(v) for v in (*ears,*votes))
            and min(ears) >= 0 and max(ears) <= settings.minimum_eye_openness and min(votes) >= threshold)


def _row(record):
    q = record.quality_evidence
    ctx = q.get("subject_context", {})
    if ctx.get("coordinated_motion") or q.get("subject_policy", {}).get("intent") in {"NATURAL","REPORTAGE"}:
        return []
    ids = ctx.get("row_ids", ())
    if not ids and q.get("effective_scene_intent") == "GROUP":
        ids = ctx.get("face_ids", ())
    return [f for f in record.face_evidence.get("face_observations", ())
            if f.get("face_id") in ids and _box(f.get("face_region"))]


def _ready(face):
    return (face.get("validity") == "VALID" and face.get("eye_status") == "OPEN"
            and face.get("head_direction") == "FRONT" and face.get("eye_gaze") not in {"SIDE","DOWN"})


def group_pose_score(record, settings):
    """Prefer the peak of a coordinated gesture or positive camera-facing evidence in a posed row."""
    context = record.quality_evidence.get("subject_context", {})
    if context.get("coordinated_motion"):
        row_ids = context.get("row_ids", ())
        angles = [f["pitch"] for f in record.face_evidence.get("face_observations", ())
                  if f.get("face_id") in row_ids and f.get("validity") == "VALID"
                  and type(f.get("pitch")) in (int, float) and isfinite(f["pitch"])]
        return abs(median(angles)) if len(angles) >= 3 else 0.
    row = _row(record)
    if not settings.eye_sensitivity or not row:
        return 0.
    return sum(_ready(f) and f.get("eye_gaze") == "CAMERA" for f in row) / len(row)


def row_pose_penalties(members):
    rows = [(r, _row(r)) for r in members]
    anchor = max((faces for _,faces in rows), key=len, default=[])
    if not anchor:
        return {}
    # Establish a camera-facing observation separately for each row member.
    # Unknown faces without a measured reference do not penalize anyone.
    tracks = defaultdict(list)
    for record, faces in rows:
        for face, observed in _matched(anchor, faces, lambda f: _center(f["face_region"])):
            tracks[id(face)].append((record,observed))
    penalties = defaultdict(int)
    for observations in tracks.values():
        clear = [(r,f) for r,f in observations if _ready(f)]
        if not clear:
            continue
        for rec, face in observations:
            if _ready(face):
                continue
            ref, other = min(clear, key=lambda item: (abs(item[0].asset.captured_at-rec.asset.captured_at),
                                                      item[0].asset.asset_id))
            metrics = _region_metrics(ref,rec,[other["face_region"],face["face_region"]])
            if metrics and metrics[0] < .53 and metrics[1] > 28:
                penalties[rec.asset.asset_id] += 1
    return penalties


def _aligned_rows(left, right):
    if len(left) != len(right):
        return False
    centers = [(_center(a["face_region"]), _center(b["face_region"])) for a,b in zip(left,right)]
    shifts = [(q[0]-p[0],q[1]-p[1]) for p,q in centers]
    dx,dy = median(x for x,_ in shifts),median(y for _,y in shifts)
    scale = median(f["face_region"][2] for f in left)
    return (max(abs(dx),abs(dy)) <= .08 and
            all(max(abs(x-dx),abs(y-dy)) < scale for x,y in shifts))


def _changed_participant(left, right, positions, image_a, image_b):
    from .moments import _compare_regions, STYLES
    if image_a is None or image_b is None:
        return None
    metrics = [_compare_regions(image_a,image_b,(a["face_region"],b["face_region"])) for a,b in zip(left,right)]
    for i in positions:
        target = metrics[i]
        if not target or target[0] >= STYLES["balanced"][2]:
            continue
        controls = [m for j,m in enumerate(metrics) if m and j != i]
        if len(controls) < 3:
            continue
        typical, residual = (median(m[k] for m in controls) for k in (0,1))
        corr_mad = median(abs(m[0]-typical) for m in controls)
        resid_mad = median(abs(m[1]-residual) for m in controls)
        # Compare with the rest of this same row. An overall change in focus
        # or camera position does not establish a change in one participant.
        if (typical >= STYLES["strict"][2] and typical-target[0] > 3*max(.02,corr_mad)
                and target[1]-residual >= 3*max(2.,resid_mad)):
            return i
    return None


def row_pose_alternatives(records, style, should_cancel=None):
    """Find a linked camera-ready comparison when a single participant changes across sets."""
    from bisect import bisect_left, bisect_right
    from functools import lru_cache
    from .moments import _preview, STYLES
    rows = []
    for record in records:
        if (len(_row(record)) < 4 or record.asset.timestamp_confidence not in {"EXIF","PROVIDED"}
                or record.asset.captured_at <= 0 or record.asset.pair_conflict or record.asset.companions
                or record.quality_evidence.get("source_requires_reanalysis")
                or "METRICS_CACHE_STALE_REANALYZE" in record.diagnostics):
            continue
        faces = sorted((f for f in record.face_evidence.get("face_observations", ())
                        if _box(f.get("face_region")) and f.get("significance") != "BACKGROUND"),
                       key=lambda f:_center(f["face_region"])[0])
        rows.append((record,faces))
    rows.sort(key=lambda item:(item[0].asset.captured_at,item[0].asset.asset_id))
    times = [r.asset.captured_at for r,_ in rows]
    out = {}
    by_id = {rec.asset.asset_id:rec for rec,_ in rows}
    @lru_cache(maxsize=8)
    def pixels(key):
        return _preview(by_id[key])
    for index,(rec,faces) in enumerate(rows):
        if should_cancel and should_cancel():
            from ..sources.fingerprints import FingerprintCancelled
            raise FingerprintCancelled()
        wanted = {id(f) for f in _row(rec) if not _ready(f)}
        if not wanted:
            continue
        span = STYLES[style][0]
        lo = max(index-24,bisect_left(times,rec.asset.captured_at-span))
        hi = min(index+25,bisect_right(times,rec.asset.captured_at+span))
        peers = sorted(((other, row) for other,row in rows[lo:hi] if other is not rec
                        and other.decision.override is not False and rec.asset.root == other.asset.root),
                       key=lambda pair:(abs(pair[0].asset.captured_at-rec.asset.captured_at),pair[0].asset.asset_id))
        tried = 0
        for other,row in peers:
            if not _aligned_rows(faces,row):
                continue
            positions = [i for i,(a,b) in enumerate(zip(faces,row)) if id(a) in wanted and _ready(b)]
            if not positions:
                continue
            idx = _changed_participant(faces,row,positions,pixels(rec.asset.asset_id),pixels(other.asset.asset_id))
            if idx is not None:
                out[rec.asset.asset_id] = {"peer_id":other.asset.asset_id,"face_id":faces[idx]["face_id"],
                                          "peer_face_id":row[idx]["face_id"], "region":faces[idx]["face_region"]}
                break
            tried += 1
            if tried >= 4:
                break
    return out
