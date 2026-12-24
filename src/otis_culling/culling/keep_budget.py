"""Keep budget: surplus keeps go to "Dự phòng".

v1 (v11.8, plan 2026-12-08-otis-v11-8-keep-budget): at most N photos per shooting
series, then an output ceiling. Still used for snapshots that carry v1 options.
v2 (v11.11, plan 2026-12-08-otis-v11-11-keep-budget-similarity, PD-01..PD-09):
no series; a keep is reserved only when it duplicates an already kept photo
(pHash, or face layout inside one duplicate group), then a hard output ceiling
trims the densest stretches first.
v3 (v11.12, plan 2026-12-08-otis-v11-12-posed-session-budget, PD-01..PD-12): the v2
duplicate pass, then long posed sessions keep a few photos per scene (keep_session.py,
SFace through the caller's IdentityRun, prefiltered runs only), then the v2 ceiling.
v5 (v11.15, plan 2026-12-09-otis-v11-15-series-dedupe, PD-03..PD-07): protected photos and the
banquet-table pass as in v3, then the series pass (keep_series.py: same people + same scene +
close in time / file order; one photo per moment, a few per series). No ceiling trim: the
ceiling and the lower mark are warnings only. Colour comes from the in-memory thumbnail or the
stored V10 preview; SFace is cache only.

Runs last in DuplicateService.apply_groups, after V10 and table coverage, on
stored evidence only (no decode, no model). It never touches review/reject
photos, manual choices, merge sources or banquet table photos. Surplus keeps
receive a ``reserve`` marker; core.policy_disposition turns those into
("reject", "KEEP_BUDGET_RESERVE"), shown in the gallery as "Dự phòng".
"""
from __future__ import annotations

from collections import Counter
from math import dist, floor, isfinite, sqrt
from time import perf_counter

KEY = "keep_budget_v1"
SUMMARY_KEY = "keep_budget_summary_v1"
KEY2 = "keep_budget_v2"
SUMMARY_KEY2 = "keep_budget_summary_v2"
KEY3 = "keep_budget_v3"
SUMMARY_KEY3 = "keep_budget_summary_v3"
KEY5 = "keep_budget_v5"
SUMMARY_KEY5 = "keep_budget_summary_v5"
KEY6 = "keep_budget_v6"
SUMMARY_KEY6 = "keep_budget_summary_v6"
REASON = "KEEP_BUDGET_RESERVE"
BACKGROUND_BREAK = 80.0      # mean-RGB distance; p95 of consecutive frames on the 576 calibration set
SUBJECT_PERSIST = 2          # frames a new subject count must hold before it starts a series
PROTECTED_KEYS = ("table_coverage", "table_toast")
# v2 constants (PD-07, calibrated on the Image\1 1689 set; not exposed in the UI).
PHASH_MAX = 48               # Hamming distance on the 256-bit pHash, as in similarity.py
PHASH_WINDOW_S = 120.0
LAYOUT_MAX = 0.20            # mean face-centre distance, in mean face widths
LAYOUT_WINDOW_S = 30.0
TABLE_WINDOW_S = 30.0
TABLE_GROUP_PHASH_MAX = 64
DENSITY_WINDOW_S = 60.0


def budget_options(policy):
    """Validated options when the snapshot enables the budget, else None."""
    options = (policy or {}).get("keep_budget")
    if not isinstance(options, dict):
        return None
    from ..domain.settings import validate_keep_budget_options
    validate_keep_budget_options(options)
    return options if options["enabled"] else None


def clear_keep_budget(record):
    for key in (KEY, SUMMARY_KEY, KEY2, SUMMARY_KEY2, KEY3, SUMMARY_KEY3, KEY5, SUMMARY_KEY5, KEY6, SUMMARY_KEY6):
        record.quality_evidence.pop(key, None)


def is_reserve(decision, quality):
    if decision.override is not None or quality.get("merge_protected"):
        return False
    # v11.17 PD-03: budget v7 writes the v6 marker key with version 7.
    return any(isinstance(m, dict) and m.get("version") in v and m.get("role") == "reserve"
               for m, v in ((quality.get(KEY), (1,)), (quality.get(KEY2), (2,)), (quality.get(KEY3), (3,)),
                            (quality.get(KEY5), (5,)), (quality.get(KEY6), (6, 7, 8, 9))))


def _id(row):
    return row.asset.asset_id


def _seconds(row):
    clock = getattr(row.asset, "capture_clock", None) or {}
    value = clock.get("seconds") if isinstance(clock, dict) else None
    if not (type(value) in (int, float) and isfinite(value)):
        value = getattr(row.asset, "captured_at", None)
    return value if type(value) in (int, float) and isfinite(value) else None


def _bucket(row):
    count = len(row.quality_evidence.get("subject_context", {}).get("face_ids", ()) or ())
    return min(count, 3)


def _background_jump(a, b):
    x, y = getattr(a, "color_signature", None), getattr(b, "color_signature", None)
    if not x or not y or len(x) < 3 or len(y) < 3:
        return False
    return sqrt(sum((p - q) ** 2 for p, q in zip(x[:3], y[:3]))) > BACKGROUND_BREAK


def _split_span(series, max_span_s):
    if len(series) < 2 or _seconds(series[-1]) - _seconds(series[0]) <= max_span_s:
        return [series]
    _, cut = max((_seconds(series[i]) - _seconds(series[i - 1]), -i) for i in range(1, len(series)))
    cut = -cut
    return _split_span(series[:cut], max_span_s) + _split_span(series[cut:], max_span_s)


def build_series(records, gap_s, max_span_s):
    """Contiguous capture runs; photos without a capture clock are their own series."""
    rows = [r for r in records if r.quality_evidence.get("policy_result")]
    timed = sorted((r for r in rows if _seconds(r) is not None), key=lambda r: (_seconds(r), r.asset.path.name, _id(r)))
    untimed = sorted((r for r in rows if _seconds(r) is None), key=lambda r: (r.asset.path.name, _id(r)))
    raw, current = [], []
    for i, row in enumerate(timed):
        if current:
            prev = current[-1]
            split = _seconds(row) - _seconds(prev) > gap_s or _background_jump(prev, row)
            if not split:
                bucket = _bucket(row)
                seen = Counter(_bucket(r) for r in current if _bucket(r))
                major = seen.most_common(1)[0][0] if seen else 0
                ahead = timed[i:i + SUBJECT_PERSIST]
                split = (bucket and major and bucket != major and len(ahead) == SUBJECT_PERSIST
                         and all(_bucket(r) == bucket for r in ahead))
            if split:
                raw.append(current)
                current = []
        current.append(row)
    if current:
        raw.append(current)
    series = [piece for run in raw for piece in _split_span(run, max_span_s)]
    return series + [[row] for row in untimed]


def _default_rank(members, settings):
    from .ranker import rank_group
    return [x.asset_id for x in rank_group(members, settings, editorial=True)]


def _protected(row):
    q = row.quality_evidence
    return row.decision.override is True or bool(q.get("merge_protected")) or any(k in q for k in PROTECTED_KEYS)


def _similarity(anchor, row):
    a, b = getattr(anchor, "phash", None), getattr(row, "phash", None)
    if not a or not b or len(a) != 32 or len(b) != 32:
        return 0
    from ..analysis import hamming_distance256
    return 256 - hamming_distance256(a, b)


def _relative_quality(anchor, row):
    a, b = getattr(anchor, "sharpness", None), getattr(row, "sharpness", None)
    if type(a) in (int, float) and type(b) in (int, float) and isfinite(a) and isfinite(b) and a > 0:
        return b / a
    return 1.0


def _sync_final(rows):
    """Keep stored policy_result.final_action/final_reason equal to the live disposition."""
    from ..core import policy_disposition
    for row in rows:
        result = row.quality_evidence.get("policy_result")
        if isinstance(result, dict):
            action, reason = policy_disposition(row.status, row.decision, row.quality_evidence)
            result.update(final_action=action, final_reason=reason)


def apply_keep_budget(records, settings, should_cancel=None, *, rank=None, identity=None):
    """Mark surplus keeps as reserve. Returns the summary, or None when disabled.

    ``identity`` is the finalization IdentityRun (cache-only on refilter); only v3 uses it.
    """
    from ..core import policy_disposition
    from .lean_retrieval_v10 import check
    touched = {id(row) for row in records if any(k in row.quality_evidence for k in (KEY, KEY2, KEY3, KEY5, KEY6))}
    for row in records:
        clear_keep_budget(row)
    options = budget_options(getattr(settings, "decision_policy", None))
    if options is None or getattr(settings, "workflow_version", 2) != 3:
        _sync_final([row for row in records if id(row) in touched])
        return None
    if options.get("version") in (6, 7, 8, 9):
        return _apply_v6(records, settings, options, touched, should_cancel, rank or _default_rank,
                         identity=identity)
    if options.get("version") == 5:
        return _apply_v5(records, settings, options, touched, should_cancel, rank or _default_rank,
                         identity=identity)
    if options.get("version") in (2, 3, 4):
        return _apply_v2(records, settings, options, touched, should_cancel, rank or _default_rank,
                         identity=identity)
    start = perf_counter()
    rank = rank or _default_rank
    cap = options["per_series_cap"]
    total = len(records)
    series = build_series(records, options["series_gap_s"], options["series_max_span_s"])
    stats = Counter()
    extras = []          # (position, anchor, row, series_id) eligible for ceiling trims
    keep_before = sum(policy_disposition(r.status, r.decision, r.quality_evidence)[0] == "keep"
                      for r in records if r.quality_evidence.get("policy_result"))
    for number, members in enumerate(series, 1):
        check(should_cancel)
        sid = f"kb-{number:04d}"
        keeps = [r for r in members
                 if policy_disposition(r.status, r.decision, r.quality_evidence)[0] == "keep"]
        if not keeps:
            continue
        protected = [r for r in keeps if _protected(r)]
        free = [r for r in keeps if not _protected(r)]
        for row in protected:
            row.quality_evidence[KEY] = dict(version=1, role="protected", series_id=sid, position=0,
                                             cause=None, anchor_id=None, anchor_name=None)
        stats["protected"] += len(protected)
        if not free:
            continue
        order = list(rank(free, settings))
        by_id = {_id(r): r for r in free}
        order = [k for k in order if k in by_id]
        order += [_id(r) for r in sorted((r for r in free if _id(r) not in order),
                                         key=lambda r: (-(r.sharpness or 0), _id(r)))]
        ranked = [by_id[k] for k in order]
        # Protected photos fill slots first; without them, the best free photo is the floor.
        allowance = max(cap - len(protected), 0) if protected else cap
        anchor = protected[0] if protected else ranked[0]
        if not protected:
            stats["floor"] += 1
        for index, row in enumerate(ranked, 1):
            kept = index <= allowance
            marker = dict(version=1, role="keep" if kept else "reserve", series_id=sid,
                          position=len(protected) + index, cause=None if kept else "CAP",
                          anchor_id=None if row is anchor else _id(anchor),
                          anchor_name=None if row is anchor else anchor.asset.path.name)
            row.quality_evidence[KEY] = marker
            if not kept:
                stats["reserved_cap"] += 1
            elif row is not anchor:
                extras.append((marker["position"], anchor, row))
    keep_after = keep_before - stats["reserved_cap"]
    limit = floor(total * options["target_max_percent"] / 100)
    if keep_after > limit:
        extras.sort(key=lambda e: (-e[0], -_similarity(e[1], e[2]), _relative_quality(e[1], e[2]), _id(e[2])))
        for _, _, row in extras:
            if keep_after <= limit:
                break
            check(should_cancel)
            row.quality_evidence[KEY].update(role="reserve", cause="CEILING")
            stats["reserved_ceiling"] += 1
            keep_after -= 1
    summary = dict(version=1, series=len(series), floor=stats["floor"], protected=stats["protected"],
                   extras_kept=keep_after - stats["floor"] - stats["protected"],
                   reserved_cap=stats["reserved_cap"], reserved_ceiling=stats["reserved_ceiling"],
                   keep_before=keep_before, keep_after=keep_after, denominator=total,
                   target_min=options["target_min_percent"], target_max=options["target_max_percent"],
                   over_ceiling=keep_after > limit,
                   below_min=total > 0 and keep_after * 100 < options["target_min_percent"] * total,
                   per_series_cap=cap, elapsed_ms=round((perf_counter() - start) * 1000, 2))
    _sync_final([row for row in records if id(row) in touched or KEY in row.quality_evidence])
    if records:
        records[0].quality_evidence[SUMMARY_KEY] = summary
    from ..diagnostics import timing
    timing.mark("KEEP_BUDGET_SUMMARY", **summary)
    return summary


def _hash_distance(a, b, cache):
    key = (id(a), id(b)) if id(a) < id(b) else (id(b), id(a))
    if key not in cache:
        x, y = getattr(a, "phash", None), getattr(b, "phash", None)
        if not x or not y or len(x) != 32 or len(y) != 32:
            cache[key] = None
        else:
            from ..analysis import hamming_distance256
            cache[key] = hamming_distance256(x, y)
    return cache[key]


def _layout(row):
    """Face centres around their centroid, in mean face widths; None below two usable faces."""
    faces = (row.quality_evidence.get("delivery_roster_v9") or {}).get("faces")
    width, height = getattr(row.asset, "width", None), getattr(row.asset, "height", None)
    if not isinstance(faces, dict) or len(faces) < 2 or not width or not height:
        return None
    points = []
    for box in faces.values():
        if not (isinstance(box, (list, tuple)) and len(box) == 4
                and all(type(v) in (int, float) and isfinite(v) for v in box)):
            return None
        x, y, w, h = box
        points.append(((x + w / 2) * width, (y + h / 2) * height, w * width))
    scale = sum(p[2] for p in points) / len(points)
    if scale <= 0:
        return None
    cx = sum(p[0] for p in points) / len(points)
    cy = sum(p[1] for p in points) / len(points)
    return sorted(((p[0] - cx) / scale, (p[1] - cy) / scale) for p in points)


def _layout_distance(a, b, layouts):
    for row in (a, b):
        if id(row) not in layouts:
            layouts[id(row)] = _layout(row)
    la, lb = layouts[id(a)], layouts[id(b)]
    if la is None or lb is None or len(la) != len(lb):
        return None
    return sum(dist(p, q) for p, q in zip(la, lb)) / len(la)


def _same_group(a, b):
    group = a.decision.group_id
    return group is not None and group == b.decision.group_id


def _duplicate_signal(a, b, cache):
    """PD-01: "PHASH"/"LAYOUT" when b duplicates a, else None. Untimed photos never match."""
    ta, tb = _seconds(a), _seconds(b)
    if ta is None or tb is None:
        return None
    gap = abs(ta - tb)
    distance = _hash_distance(a, b, cache["hash"])
    if gap <= PHASH_WINDOW_S and distance is not None and distance <= PHASH_MAX:
        return "PHASH"
    if gap <= LAYOUT_WINDOW_S and _same_group(a, b):
        layout = _layout_distance(a, b, cache["layout"])
        if layout is not None and layout <= LAYOUT_MAX:
            return "LAYOUT"
    return None


def _table_link(a, b, cache):
    """PD-02: two banquet-table photos of the same moment."""
    ta, tb = _seconds(a), _seconds(b)
    if ta is None or tb is None or abs(ta - tb) > TABLE_WINDOW_S:
        return False
    distance = _hash_distance(a, b, cache["hash"])
    return distance is not None and (distance <= PHASH_MAX
                                     or (_same_group(a, b) and distance <= TABLE_GROUP_PHASH_MAX))


def _components(rows, window, linked, should_cancel):
    """Connected components of ``linked``, scanning only pairs inside the time window."""
    from .lean_retrieval_v10 import check
    parent = {id(r): id(r) for r in rows}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    timed = sorted((r for r in rows if _seconds(r) is not None), key=lambda r: (_seconds(r), _id(r)))
    for i, a in enumerate(timed):
        check(should_cancel)
        for b in timed[i + 1:]:
            if _seconds(b) - _seconds(a) > window:
                break
            if find(id(a)) != find(id(b)) and linked(a, b):
                parent[find(id(a))] = find(id(b))
    groups = {}
    for row in sorted(rows, key=lambda r: (_seconds(r) is None, _seconds(r) or 0.0, _id(r))):
        groups.setdefault(find(id(row)), []).append(row)
    return list(groups.values())


def _ranked(rows, settings, rank):
    by_id = {_id(r): r for r in rows}
    order = [k for k in rank(rows, settings) if k in by_id]
    order += [_id(r) for r in sorted((r for r in rows if _id(r) not in order),
                                     key=lambda r: (-(r.sharpness or 0), _id(r)))]
    return [by_id[k] for k in dict.fromkeys(order)]


def _marker2(role, cause=None, signal=None, anchor=None, version=2):
    return dict(version=version, role=role, cause=cause, signal=signal,
                anchor_id=_id(anchor) if anchor is not None else None,
                anchor_name=anchor.asset.path.name if anchor is not None else None)


def _greedy(ranked, kept, link):
    """Walk in rank order; reserve a photo that matches an already kept one (no transitivity)."""
    out = []
    for row in ranked:
        hit = next(((k, s) for k in kept for s in (link(k, row),) if s), None)
        if hit:
            out.append((row, hit[0], hit[1]))
        else:
            kept.append(row)
    return out


def _collect_vectors(rows, identity, should_cancel):
    """PD-12: SFace vectors for the roster faces of prefiltered frames, through IdentityRun only.

    Returns ({asset_id: {face_id: vector}}, Counter). A frame counts only when every roster
    face has a vector; incomplete frames are counted as missing and left out (abstain).
    Cache hits/new are vector counts, from the identity cache row count before and after.
    """
    from .keep_session import roster
    from .lean_retrieval_v10 import check
    vectors, stats = {}, Counter()
    cache_db = getattr(getattr(identity, "cache", None), "db", None)

    def stored():
        try:
            return cache_db.execute("SELECT count(*) FROM face_identity_v9_v1").fetchone()[0]
        except Exception:
            return None
    before = stored() if cache_db is not None else None
    returned = 0
    for row in rows:
        check(should_cancel)
        faces = list(roster(row).get("faces") or {})
        if not faces:
            continue
        stats["identity_frames"] += 1
        got = identity.collect(row, requested_face_ids=faces) or {}
        own = {fid: got.get(fid) for fid in faces}
        returned += sum(v is not None for v in own.values())
        if all(v is not None for v in own.values()):
            vectors[row.asset.asset_id] = own
        else:
            stats["identity_missing"] += 1
    after = stored() if before is not None else None
    if before is not None and after is not None:
        new = max(after - before, 0)
    else:
        new = 0 if getattr(identity, "cached_only", False) else returned
    stats["identity_new"] = min(new, returned)
    stats["identity_cache_hits"] = returned - stats["identity_new"]
    return vectors, stats


def _session_caps(settings):
    """PD-06: the snapshot's own solo_cap/duo_cap (the V10 shoot options), else the defaults."""
    from ..domain.settings import SHOOT_DEFAULTS, validate_shoot_options
    shoot = (getattr(settings, "decision_policy", None) or {}).get("shoot_options")
    try:
        validate_shoot_options(shoot)
    except Exception:
        shoot = SHOOT_DEFAULTS
    return {"SOLO": shoot["solo_cap"], "DUO": shoot["duo_cap"]}


def _session_cap_default():
    from .keep_session import SESSION_CAP
    return SESSION_CAP


def _session_pass(records, settings, rank, identity, should_cancel, key, cap=None):
    """PD-02..PD-08: trim long posed sessions; only rows still marked ``keep`` are reserved."""
    from . import keep_session as ks
    from .lean_retrieval_v10 import check
    start = perf_counter()
    stats = Counter()
    runs = ks.candidate_runs(records)
    if runs and identity is None:
        stats["session_abstain"] = len(runs)
    elif runs:
        vectors, counts = _collect_vectors([r for run in runs for r in run], identity, should_cancel)
        stats.update(counts)
        caps = _session_caps(settings)
        for run in runs:
            check(should_cancel)
            sessions = ks.build_sessions(run, vectors)
            posed = [s for s in sessions if len(s) >= ks.MIN_POSED]
            stats["sessions"] += len(sessions)
            if not posed:
                stats["session_abstain"] += 1
            for session in posed:
                stats["posed_sessions"] += 1
                stats["scenes"] += len(ks.split_scenes(session))
                for row, anchor in ks.select_session(session, settings, rank, caps,
                                                     ks.SESSION_CAP if cap is None else cap):
                    marker = row.quality_evidence.get(key)
                    if isinstance(marker, dict) and marker.get("role") == "keep":
                        row.quality_evidence[key] = _marker2("reserve", "SESSION", None, anchor, 3)
                        stats["reserved_session"] += 1
    stats["session_ms"] = round((perf_counter() - start) * 1000, 2)
    return stats


def _apply_v2(records, settings, options, touched, should_cancel, rank, identity=None):
    """v2 and v3 share the duplicate pass and the ceiling; v3 adds the session pass between them."""
    from ..core import policy_disposition
    from .lean_retrieval_v10 import check
    # v11.14 PD-03: settings v4 = the v3 algorithm, markers and summary, with the cap as a setting.
    version = 3 if options.get("version") in (3, 4) else 2
    key = KEY3 if version == 3 else KEY2

    def mark(*args):
        return _marker2(*args, version=version)
    start = perf_counter()
    total = len(records)
    cache = {"hash": {}, "layout": {}}
    stats = Counter()
    candidates = [r for r in records if r.quality_evidence.get("policy_result")
                  and policy_disposition(r.status, r.decision, r.quality_evidence)[0] == "keep"]
    hard = [r for r in candidates if r.decision.override is True or r.quality_evidence.get("merge_protected")]
    hard_ids = {id(r) for r in hard}
    table = [r for r in candidates if id(r) not in hard_ids
             and any(k in r.quality_evidence for k in PROTECTED_KEYS)]
    table_ids = {id(r) for r in table}
    free = [r for r in candidates if id(r) not in hard_ids and id(r) not in table_ids]
    for row in hard:
        row.quality_evidence[key] = mark("protected")
    # Banquet tables: keep one photo per table moment (owner decision "Cho phép, giữ 1").
    table_kept = []
    for members in _components(table, TABLE_WINDOW_S, lambda a, b: _table_link(a, b, cache), should_cancel):
        check(should_cancel)
        kept = []
        for row, anchor, _ in _greedy(_ranked(members, settings, rank), kept,
                                      lambda k, r: "TABLE" if _table_link(k, r, cache) else None):
            row.quality_evidence[key] = mark("reserve", "SIMILAR", "TABLE", anchor)
            stats["reserved_table"] += 1
        for row in kept:
            row.quality_evidence[key] = mark("table")
        table_kept += kept
    # Everything else: reserve only true duplicates of a kept photo.
    fixed = hard + table_kept
    fixed_ids = {id(r) for r in fixed}
    position = {}
    link = lambda a, b: _duplicate_signal(a, b, cache)
    for members in _components(free + fixed, PHASH_WINDOW_S, link, should_cancel):
        check(should_cancel)
        own = [r for r in members if id(r) not in fixed_ids]
        if not own:
            continue
        ranked = _ranked(own, settings, rank)
        position.update((id(r), i) for i, r in enumerate(ranked, 1))
        kept = [r for r in members if id(r) in fixed_ids]
        for row, anchor, signal in _greedy(ranked, kept, link):
            row.quality_evidence[key] = mark("reserve", "SIMILAR", signal, anchor)
            stats["reserved_" + signal.lower()] += 1
        for row in kept:
            if id(row) not in fixed_ids:
                row.quality_evidence[key] = mark("keep")
    session_cap = options.get("session_cap", _session_cap_default())
    session = (_session_pass(records, settings, rank, identity, should_cancel, key, session_cap)
               if version == 3 else None)
    keep_rows = [r for r in candidates if r.quality_evidence[key]["role"] != "reserve"]
    keep_after = len(keep_rows)
    limit = floor(total * options["target_max_percent"] / 100)
    # PD-03 hard ceiling: trim the densest stretch first; never protected, table, untimed or lone photos.
    if keep_after > limit:
        from bisect import bisect_left, bisect_right
        times = sorted(_seconds(r) for r in keep_rows if _seconds(r) is not None)
        trimmable = [r for r in keep_rows if r.quality_evidence[key]["role"] == "keep" and _seconds(r) is not None]
        live = [r for r in keep_rows if _seconds(r) is not None]

        def density(row):
            t = _seconds(row)
            return bisect_right(times, t + DENSITY_WINDOW_S) - bisect_left(times, t - DENSITY_WINDOW_S) - 1

        def nearest(row):
            t = _seconds(row)
            values = [_hash_distance(row, k, cache["hash"]) for k in live
                      if k is not row and abs(_seconds(k) - t) <= DENSITY_WINDOW_S]
            return min((v for v in values if v is not None), default=257)

        while keep_after > limit and trimmable:
            check(should_cancel)
            scored = [(density(r), r) for r in trimmable]
            top = max(d for d, _ in scored)
            if top <= 0:
                break
            row = max((r for d, r in scored if d == top),
                      key=lambda r: (-nearest(r), position.get(id(r), 0), -(r.sharpness or 0), _id(r)))
            row.quality_evidence[key] = mark("reserve", "CEILING")
            trimmable.remove(row)
            live.remove(row)
            times.pop(bisect_left(times, _seconds(row)))
            stats["reserved_ceiling"] += 1
            keep_after -= 1
    reserved_similar = stats["reserved_phash"] + stats["reserved_layout"] + stats["reserved_table"]
    summary = dict(version=version, candidates=len(candidates), protected=len(hard), table_kept=len(table_kept),
                   reserved_similar=reserved_similar, reserved_phash=stats["reserved_phash"],
                   reserved_layout=stats["reserved_layout"], reserved_table=stats["reserved_table"],
                   reserved_ceiling=stats["reserved_ceiling"], keep_before=len(candidates),
                   keep_after=keep_after, denominator=total, limit=limit,
                   target_min=options["target_min_percent"], target_max=options["target_max_percent"],
                   over_ceiling=keep_after > limit,
                   below_min=total > 0 and keep_after * 100 < options["target_min_percent"] * total,
                   elapsed_ms=round((perf_counter() - start) * 1000, 2))
    if session is not None:
        summary.update({k: session[k] for k in (
            "sessions", "posed_sessions", "scenes", "reserved_session", "identity_frames",
            "identity_cache_hits", "identity_new", "identity_missing", "session_abstain", "session_ms")},
                       session_cap=session_cap)
    _sync_final([row for row in records if id(row) in touched or key in row.quality_evidence])
    if records:
        records[0].quality_evidence[SUMMARY_KEY3 if version == 3 else SUMMARY_KEY2] = summary
    from ..diagnostics import timing
    timing.mark("KEEP_BUDGET_SUMMARY", **summary)
    return summary


def _apply_v5(records, settings, options, touched, should_cancel, rank, identity=None):
    """PD-03: protected + banquet tables as in v3, then the series pass; no ceiling trim (PD-06)."""
    from ..core import policy_disposition
    from . import keep_series as ks
    from .lean_retrieval_v10 import check

    def mark(role, cause=None, signal=None, anchor=None, series_id=None):
        marker = _marker2(role, cause, signal, anchor, version=5)
        marker["series_id"] = series_id
        return marker
    start = perf_counter()
    total = len(records)
    cache = {"hash": {}, "layout": {}}
    stats = Counter()
    candidates = [r for r in records if r.quality_evidence.get("policy_result")
                  and policy_disposition(r.status, r.decision, r.quality_evidence)[0] == "keep"]
    hard = [r for r in candidates if r.decision.override is True or r.quality_evidence.get("merge_protected")]
    hard_ids = {id(r) for r in hard}
    table = [r for r in candidates if id(r) not in hard_ids
             and any(k in r.quality_evidence for k in PROTECTED_KEYS)]
    table_ids = {id(r) for r in table}
    free = [r for r in candidates if id(r) not in hard_ids and id(r) not in table_ids]
    for row in hard:
        row.quality_evidence[KEY5] = mark("protected")
    table_kept = []
    for members in _components(table, TABLE_WINDOW_S, lambda a, b: _table_link(a, b, cache), should_cancel):
        check(should_cancel)
        kept = []
        for row, anchor, _ in _greedy(_ranked(members, settings, rank), kept,
                                      lambda k, r: "TABLE" if _table_link(k, r, cache) else None):
            row.quality_evidence[KEY5] = mark("reserve", "SIMILAR", "TABLE", anchor)
            stats["reserved_table"] += 1
        for row in kept:
            row.quality_evidence[KEY5] = mark("table")
        table_kept += kept
    fixed = hard + table_kept
    fixed_ids = {id(r) for r in fixed}
    pool = free + fixed
    connection = getattr(identity, "connection", None)
    looks, look_stats = ks.collect_looks(pool, connection, should_cancel)
    faces, face_stats = ks.collect_faces(pool, connection, should_cancel)
    series_start = perf_counter()
    cues = ks.Cues(records, looks, faces)
    cap = options["series_cap"]
    series = ks.build_series(cues, pool, should_cancel)
    for number, members in enumerate(series, 1):
        check(should_cancel)
        sid = f"ks-{number:04d}"
        for row in members:
            if id(row) in fixed_ids:
                row.quality_evidence[KEY5]["series_id"] = sid
        for row, role, cause, anchor in ks.select_series(cues, members, fixed_ids,
                                                         lambda rows: _ranked(rows, settings, rank), cap):
            row.quality_evidence[KEY5] = mark(role, cause, None, anchor, sid)
            if role == "reserve":
                stats["reserved_" + cause.lower()] += 1
    keep_after = sum(r.quality_evidence[KEY5]["role"] != "reserve" for r in candidates)
    limit = floor(total * options["target_max_percent"] / 100)
    summary = dict(version=5, candidates=len(candidates), protected=len(hard), table_kept=len(table_kept),
                   reserved_table=stats["reserved_table"], series=len(series),
                   multi_series=sum(len(s) > 1 for s in series),
                   largest_series=max((len(s) for s in series), default=0),
                   reserved_moment=stats["reserved_moment"], reserved_series=stats["reserved_series"],
                   look_thumbnail=look_stats["look_thumbnail"], look_preview=look_stats["look_preview"],
                   look_missing=look_stats["look_missing"], identity_frames=face_stats["identity_frames"],
                   identity_cache_hits=face_stats["identity_cache_hits"],
                   identity_missing=face_stats["identity_missing"], series_cap=cap,
                   keep_before=len(candidates), keep_after=keep_after, denominator=total, limit=limit,
                   target_min=options["target_min_percent"], target_max=options["target_max_percent"],
                   over_ceiling=keep_after > limit,
                   below_min=total > 0 and keep_after * 100 < options["target_min_percent"] * total,
                   look_ms=look_stats["look_ms"], series_ms=round((perf_counter() - series_start) * 1000, 2),
                   elapsed_ms=round((perf_counter() - start) * 1000, 2))
    _sync_final([row for row in records if id(row) in touched or KEY5 in row.quality_evidence])
    if records:
        records[0].quality_evidence[SUMMARY_KEY5] = summary
    from ..diagnostics import timing
    timing.mark("KEEP_BUDGET_SUMMARY", **summary)
    return summary


def _apply_v6(records, settings, options, touched, should_cancel, rank, identity=None):
    """v11.16 PD-03..PD-09: v5 protected + tables + series, then pose groups and the representative
    check. Ceiling and lower mark only warn (as v5). v11.17 PD-03: budget v7 runs here too (decor
    layout groups); markers keep the v6 keys and record the real version."""
    from ..core import policy_disposition
    from . import keep_series as ks
    from .lean_retrieval_v10 import check

    def mark(role, cause=None, signal=None, anchor=None, series_id=None, pose_id=None):
        marker = _marker2(role, cause, signal, anchor, version=options["version"])
        marker.update(series_id=series_id, pose_id=pose_id)
        return marker
    start = perf_counter()
    total = len(records)
    cache = {"hash": {}, "layout": {}}
    stats = Counter()
    candidates = [r for r in records if r.quality_evidence.get("policy_result")
                  and policy_disposition(r.status, r.decision, r.quality_evidence)[0] == "keep"]
    hard = [r for r in candidates if r.decision.override is True or r.quality_evidence.get("merge_protected")]
    hard_ids = {id(r) for r in hard}
    table = [r for r in candidates if id(r) not in hard_ids
             and any(k in r.quality_evidence for k in PROTECTED_KEYS)]
    table_ids = {id(r) for r in table}
    free = [r for r in candidates if id(r) not in hard_ids and id(r) not in table_ids]
    for row in hard:
        row.quality_evidence[KEY6] = mark("protected")
    table_kept = []
    for members in _components(table, TABLE_WINDOW_S, lambda a, b: _table_link(a, b, cache), should_cancel):
        check(should_cancel)
        kept = []
        for row, anchor, _ in _greedy(_ranked(members, settings, rank), kept,
                                      lambda k, r: "TABLE" if _table_link(k, r, cache) else None):
            row.quality_evidence[KEY6] = mark("reserve", "SIMILAR", "TABLE", anchor)
            stats["reserved_table"] += 1
        for row in kept:
            row.quality_evidence[KEY6] = mark("table")
        table_kept += kept
    fixed = hard + table_kept
    fixed_ids = {id(r) for r in fixed}
    pool = free + fixed
    connection = getattr(identity, "connection", None)
    pixels = ks.Pixels(connection, source_fallback=True)
    looks, look_stats = ks.collect_looks(pool, connection, should_cancel, pixels=pixels)
    faces, face_stats = ks.collect_faces(pool, connection, should_cancel)
    series_start = perf_counter()
    cues = ks.Cues(records, looks, faces)
    cues.protect_framing = options["version"] == 9
    encoder = ks.SubjectEncoder(pixels, should_cancel)
    ranked = lambda rows: _ranked(rows, settings, rank)
    series = ks.build_series(cues, pool, should_cancel)
    group_of, kept_rows, pose_total = {}, [], 0
    for number, members in enumerate(series, 1):
        check(should_cancel)
        sid = f"ks-{number:04d}"
        groups = ks.pose_groups(cues, members, encoder, options["keep_orientations"],
                                options.get("decor_layout", False))
        pose_total += len(groups)
        for gi, group in enumerate(groups):
            for row in group:
                group_of[id(row)] = (group, sid, f"{sid}-p{gi + 1}")
                if id(row) in fixed_ids:
                    row.quality_evidence[KEY6].update(series_id=sid, pose_id=f"{sid}-p{gi + 1}")
                    kept_rows.append(row)
        for row, role, cause, anchor, gi in ks.select_pose(cues, members, groups, fixed_ids, ranked,
                                                          options["pose_cap"], options["moment_scope"]):
            row.quality_evidence[KEY6] = mark(role, cause, None, anchor, sid, f"{sid}-p{gi + 1}")
            if role == "reserve":
                stats["reserved_" + cause.lower()] += 1
            else:
                kept_rows.append(row)
    rep_start = perf_counter()
    dependents = {}
    if options["version"] == 9:
        for row in candidates:
            anchor = row.quality_evidence[KEY6].get("anchor_id")
            if anchor:
                dependents.setdefault(anchor, []).append(row)
        swaps = ks.verified_representatives(cues, kept_rows, fixed_ids, ranked, dependents, should_cancel)
    else:
        swaps = ks.representative_check(cues, kept_rows, fixed_ids, lambda r: group_of[id(r)][0], ranked)
    for lose, replacement, win in swaps:
        for row in dependents.get(_id(lose), ()):
            row.quality_evidence[KEY6].update(anchor_id=_id(win), anchor_name=win.asset.path.name)
        _, sid, pid = group_of[id(lose)]
        lose.quality_evidence[KEY6] = mark("reserve", "SIMILAR", "REPRESENTATIVE", win, sid, pid)
        if replacement is not None:
            _, rsid, rpid = group_of[id(replacement)]
            replacement.quality_evidence[KEY6] = mark("keep", None, None, None, rsid, rpid)
            stats["rep_swapped"] += 1
        else:
            stats["rep_reserved"] += 1
    rep_ms = round((perf_counter() - rep_start) * 1000, 2)
    if options.get("fit_mode") == "range":
        stats.update(_soft_range(candidates, total, cues, ranked, mark, should_cancel))
    fit = _fit(candidates, options, total, ranked, mark) if options.get("fit_mode") in ("percent", "count") else None
    keep_after = sum(r.quality_evidence[KEY6]["role"] != "reserve" for r in candidates)
    limit = fit["fit_target"] if fit else floor(total * options["target_max_percent"] / 100)
    subject = encoder.stats
    summary = dict(version=options["version"], candidates=len(candidates), protected=len(hard), table_kept=len(table_kept),
                   reserved_table=stats["reserved_table"], series=len(series),
                   multi_series=sum(len(s) > 1 for s in series),
                   largest_series=max((len(s) for s in series), default=0), pose_groups=pose_total,
                   reserved_moment=stats["reserved_moment"], reserved_pose=stats["reserved_pose"],
                   rep_swapped=stats["rep_swapped"], rep_reserved=stats["rep_reserved"],
                   look_thumbnail=look_stats["look_thumbnail"], look_preview=look_stats["look_preview"],
                   look_source=look_stats["look_source"], look_missing=look_stats["look_missing"],
                   subject_encoded=subject["subject_encoded"], subject_missing=subject["subject_missing"],
                   identity_frames=face_stats["identity_frames"],
                   identity_cache_hits=face_stats["identity_cache_hits"],
                   identity_missing=face_stats["identity_missing"], pose_cap=options["pose_cap"],
                   moment_scope=options["moment_scope"], keep_orientations=options["keep_orientations"],
                   keep_before=len(candidates), keep_after=keep_after, denominator=total, limit=limit,
                   target_min=options["target_min_percent"], target_max=options["target_max_percent"],
                   over_ceiling=keep_after > limit,
                   below_min=total > 0 and keep_after * 100 < options["target_min_percent"] * total,
                   look_ms=look_stats["look_ms"], subject_ms=round(subject["subject_ms"], 2),
                   series_ms=round((rep_start - series_start) * 1000, 2), rep_ms=rep_ms,
                   elapsed_ms=round((perf_counter() - start) * 1000, 2))
    if "decor_layout" in options:
        summary.update(decor_layout=options["decor_layout"], layout_encoded=subject["layout_encoded"],
                       layout_missing=subject["layout_missing"])
    if "fit_mode" in options:
        # v11.19 PD-F2: in v8 the old marks are hidden; only a fit target can warn.
        summary.update(fit_mode=options["fit_mode"])
        if options["fit_mode"] == "range":
            summary.update(range_added=stats["range_added"], range_removed=stats["range_removed"])
        if options["fit_mode"] != "range":
            summary.update(over_ceiling=False, below_min=False)
        if fit:
            summary.update(fit, over_ceiling=keep_after > limit, below_min=keep_after < limit)
    _sync_final([row for row in records if id(row) in touched or KEY6 in row.quality_evidence])
    if records:
        records[0].quality_evidence[SUMMARY_KEY6] = summary
    from ..diagnostics import timing
    timing.mark("KEEP_BUDGET_SUMMARY", **summary)
    return summary


def _soft_range(candidates, total, cues, ranked, mark, should_cancel):
    """Only change optional views. A quota alone is never evidence of redundancy."""
    from . import keep_series as ks
    from .lean_retrieval_v10 import check
    from .variants import compare_variants, protects_action
    from collections import defaultdict

    def marker(row):
        return row.quality_evidence[KEY6]

    by_series = defaultdict(list)
    anchors = set()
    alive = {}
    for row in candidates:
        m = marker(row)
        if m["role"] != "reserve":
            by_series[m["series_id"]].append(row)
            alive[cues.position[id(row)]] = row
        elif m.get("anchor_id"):
            anchors.add(m["anchor_id"])
    lo, hi = (total + 3) // 4, total * 3 // 10
    delta = Counter()
    if len(alive) > hi:
        for members in sorted(by_series.values(), key=len, reverse=True):
            if len(alive) <= hi:
                break
            if len(members) < 2:
                continue
            order = ranked(members)
            for i in range(len(order)-1, 0, -1):
                check(should_cancel)
                if len(alive) <= hi:
                    break
                row = order[i]
                m = marker(row)
                if m["role"] != "keep" or _id(row) in anchors:
                    continue
                for win in order[:i]:
                    if (ks.headcount(row) != ks.headcount(win) or not ks.same_series(cues, win, row)
                            or cues.different_person(row, win) or cues.different_person(win, row)
                            or ks.framing_conflict(row, win) or protects_action(row, win)
                            or compare_variants(win, row).state != "CONFIRMED"):
                        continue
                    row.quality_evidence[KEY6] = mark("reserve", "SIMILAR", "REPRESENTATIVE",
                                                      win, m["series_id"], m["pose_id"])
                    anchors.add(_id(win))
                    del alive[cues.position[id(row)]]
                    delta["range_removed"] += 1
                    break
    elif len(alive) < lo:
        # Only a pose-cap exclusion can be a genuinely additional view.
        extras = [r for r in candidates if marker(r).get("cause") == "POSE"
                  and r.decision.override is None and not _fit_warnings(r)]
        for row in (ranked(extras) if extras else []):
            check(should_cancel)
            if len(alive) >= lo:
                break
            m = marker(row)
            peers = by_series[m["series_id"]]
            pos = cues.position[id(row)]
            if not peers or any(ks.near_identical(cues, row, alive[j])
                                for j in range(pos-ks.REP_FILES, pos+ks.REP_FILES+1) if j in alive):
                continue
            if any(compare_variants(row, other).state != "VARIANT" for other in peers):
                continue
            row.quality_evidence[KEY6] = mark("keep", None, None, None, m["series_id"], m["pose_id"])
            alive[pos] = row
            peers.append(row)
            delta["range_added"] += 1
    return delta


FIT_ADD_TIERS = ("POSE", "REPRESENTATIVE", "MOMENT")


def _fit_warnings(row):
    """Suspicions that applied to a kept photo but did not decide it (fewer = cleaner)."""
    rules = row.quality_evidence.get("policy_result", {}).get("rules", ())
    return sum(1 for rule in rules if isinstance(rule, dict) and rule.get("applies")
               and rule.get("action") in ("reject", "review"))


def _fit_add_tier(marker):
    cause, signal = marker.get("cause"), marker.get("signal")
    if cause == "POSE":
        return "POSE"
    if cause == "SIMILAR" and signal in ("REPRESENTATIVE", "TABLE"):
        return "REPRESENTATIVE"
    if cause == "MOMENT":
        return "MOMENT"
    return None


def _fit(candidates, options, total, ranked, mark):
    """v11.19 T1 (keep budget v8): move reserves to Đạt, or Đạt to reserve, until the target.

    Only budget markers change: manual Giữ/Bỏ, merge-protected photos and photos rejected for a real
    defect are never touched (they are not reserves). Order is in the v11.19 plan, Đề xuất 1.
    """
    target = (min(total, floor(total * options["fit_percent"] / 100)) if options["fit_mode"] == "percent"
              else min(total, options["fit_count"]))
    marker = lambda r: r.quality_evidence[KEY6]
    series_of = lambda r: marker(r).get("series_id") or f"solo-{_id(r)}"
    keeps = Counter(series_of(r) for r in candidates if marker(r)["role"] != "reserve")
    keep = sum(keeps.values())
    order = {_id(r): i for i, r in enumerate(ranked(list(candidates)))}
    quality = lambda r: (_fit_warnings(r), order.get(_id(r), len(order)), _id(r))
    added, removed, unique_removed = Counter(), Counter(), 0
    if keep < target:
        for tier in FIT_ADD_TIERS:
            pools = {}
            for row in candidates:
                if marker(row)["role"] == "reserve" and _fit_add_tier(marker(row)) == tier:
                    pools.setdefault(series_of(row), []).append(row)
            for rows in pools.values():
                rows.sort(key=quality)
            while keep < target and pools:
                sid = min(pools, key=lambda s: (keeps[s], quality(pools[s][0]), s))
                row = pools[sid].pop(0)
                if not pools[sid]:
                    del pools[sid]
                old = marker(row)
                row.quality_evidence[KEY6] = mark("keep", "FIT", tier, None, old.get("series_id"),
                                                  old.get("pose_id"))
                keeps[sid] += 1
                keep += 1
                added[tier] += 1
    elif keep > target:
        def droppable(row):
            return marker(row)["role"] in ("keep", "table")
        # Bậc 1: series with the most Đạt first; never the series' last Đạt here.
        while keep > target:
            pool = [r for r in candidates if droppable(r) and keeps[series_of(r)] >= 2]
            if not pool:
                break
            row = min(pool, key=lambda r: (-keeps[series_of(r)], marker(r)["role"] == "table",
                                           -_fit_warnings(r), -order.get(_id(r), len(order)), _id(r)))
            removed["SERIES"] += 1
            _fit_drop(row, marker, mark, keeps, series_of)
            keep -= 1
        # Bậc 2 (OD-3): a moment's only Đạt goes only with "Fit tuyệt đối".
        if keep > target and options.get("fit_absolute"):
            pool = sorted((r for r in candidates if droppable(r)),
                          key=lambda r: (marker(r)["role"] == "table", -_fit_warnings(r),
                                         -order.get(_id(r), len(order)), _id(r)))
            for row in pool:
                if keep <= target:
                    break
                _fit_drop(row, marker, mark, keeps, series_of)
                removed["UNIQUE"] += 1
                unique_removed += 1
                keep -= 1
    return dict(fit_target=target, fit_added=dict(added), fit_removed=dict(removed),
                fit_short=max(0, target - keep), fit_over=max(0, keep - target),
                fit_unique_removed=unique_removed)


def _fit_drop(row, marker, mark, keeps, series_of):
    old = marker(row)
    keeps[series_of(row)] -= 1
    row.quality_evidence[KEY6] = mark("reserve", "FIT", "OVER", None, old.get("series_id"), old.get("pose_id"))


def budget_status(records):
    summary = next((r.quality_evidence.get(key) for key in (SUMMARY_KEY6, SUMMARY_KEY5, SUMMARY_KEY3, SUMMARY_KEY2,
                                                            SUMMARY_KEY)
                    for r in records
                    if r.quality_evidence.get(key)), None)
    if not summary or not summary.get("denominator"):
        return ""
    from ..core import policy_disposition
    reserve = sum(policy_disposition(r.status, r.decision, r.quality_evidence) == ("reject", REASON)
                  for r in records if r.quality_evidence.get("policy_result"))
    keep = sum(policy_disposition(r.status, r.decision, r.quality_evidence)[0] == "keep"
               for r in records if r.quality_evidence.get("policy_result"))
    total = summary["denominator"]
    text = f"Ngân sách: Đạt {keep}/{total} ({keep * 100 / total:.1f}%) · Dự phòng {reserve}"
    if summary.get("fit_mode") == "range":
        text += " · mục tiêu 25–30%"
        if summary.get("below_min"):
            text += " · dưới mốc, không bù ảnh trùng"
        if summary.get("over_ceiling"):
            text += " · vượt mốc để giữ nội dung khác biệt hoặc ảnh được bảo vệ"
        return text
    if summary.get("over_ceiling"):
        text += {5: " · vượt trần (cảnh báo)", 6: " · vượt trần (cảnh báo)", 7: " · vượt trần (cảnh báo)",
                 8: "", 2: " · vượt trần (còn ảnh không thể cắt)",
                 3: " · vượt trần (còn ảnh không thể cắt)"}.get(summary.get("version"), " · vượt trần do phủ loạt")
    if summary.get("version") in (8, 9) and summary.get("fit_target") is not None:
        # v11.19 T1: a fit target replaces the warning marks.
        if summary.get("fit_short"):
            text += f" · thiếu {summary['fit_short']} so với mục tiêu {summary['fit_target']}"
        elif summary.get("fit_over"):
            text += f" · thừa {summary['fit_over']} so với mục tiêu {summary['fit_target']}"
        return text
    if summary.get("below_min"):
        text += " · dưới mốc"
    return text
