"""Scene-local retouch plans. A face index identifies a crop in ONE frame only."""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from io import BytesIO
import json
from math import dist, isfinite
from statistics import median
from pathlib import Path
import os
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, ZIP_DEFLATED

import numpy as np
from PIL import Image, ImageOps

from ..core import record_outcome
from ..sources.fingerprints import capture_source_fingerprints
from ..storage.transactions import atomic_write

PLAN = "merge_plan_v3"
POLICY = "merge_manual_v3"
PROTECT = "merge_protected"
REQUESTED = "merge_requested_v3"
EXTERNAL = "merge_independent_pin_v3"
SCOPE = "merge_scope_v3"
PAIR = "merge_manual_pair_v1"
KEYS = (PLAN, POLICY, PROTECT, REQUESTED, EXTERNAL, SCOPE, "merge_legacy_prior", PAIR)


def pending_pair(record):
    pair = record.quality_evidence.get(PAIR)
    if (isinstance(pair, list) and len(pair) == 2 and all(isinstance(key, str) and key for key in pair)
            and pair[0] < pair[1] and record.asset.asset_id in pair):
        return tuple(pair)
    return None


def plan_overlaps(records, ids):
    return any(ids.intersection(plan_ids(plan)) for row in records
               for field in (PLAN, REQUESTED) if (plan := row.quality_evidence.get(field)))


def apply_merge_state(records, staged, merge, settings):
    before, after = merge
    changes = {row.asset.asset_id: row for row in staged}
    current = {row.asset.asset_id: row for row in records}
    if set(before) != set(after) or set(after) != set(changes) or len(changes) != 2:
        raise ValueError("Lần chỉnh sửa nguồn ghép không còn hợp lệ.")
    if plan_overlaps(records, set(changes)):
        raise ValueError("Ảnh đang thuộc kế hoạch ghép. Hãy sửa kế hoạch trước.")
    rerank = {}
    for key, pair in after.items():
        source = current[key]
        quality = source.quality_evidence
        if quality.get(PAIR) != before[key] or quality.get(EXTERNAL):
            raise ValueError("Nguồn ghép đã thay đổi. Hãy mở lại phiên để làm mới.")
        if before[key] is None and quality.get(PROTECT):
            raise ValueError("Ảnh đang được bảo vệ làm nguồn ghép.")
        row = deepcopy(changes[key])
        if pair is None:
            row.quality_evidence.pop(PAIR, None)
            row.quality_evidence.pop(PROTECT, None)
        else:
            row.quality_evidence[PAIR] = list(pair)
            row.quality_evidence[PROTECT] = True
        rerank[key] = row
    include_scene_peers(records, rerank, changes)
    _refresh_decisions(rerank.values(), settings)
    from .delivery_context import stage_delivery_changes
    return stage_delivery_changes(records,list(rerank.values()),invalidate=True)



def valid_rect(rect):
    return (isinstance(rect, (list, tuple)) and len(rect) == 4 and
            all(type(x) in (int, float) and isfinite(x) for x in rect) and
            min(rect[:2]) >= 0 and min(rect[2:]) > 0 and
            rect[0] + rect[2] <= 1.000001 and rect[1] + rect[3] <= 1.000001)


def faces(record):
    observations = record.face_evidence.get("face_observations", ())
    if not observations:
        observations = [{"face_id": f"face-{i}", "face_region": box}
                        for i, box in enumerate(record.face_regions)]
    return {str(f["face_id"]): f for f in observations
            if isinstance(f, dict) and f.get("face_id") is not None and valid_rect(f.get("face_region"))}


def measured(value):
    return type(value) in (int, float) and isfinite(value)


def _tracks(record):
    tracks = {}
    for face in faces(record).values():
        track = face.get("scene_person_id")
        if (not track or face.get("match_confidence") != "HIGH"
                or face.get("significance") not in {"SUBJECT", "PINNED"}):
            continue
        tracks[track] = face if track not in tracks else None
    return {track: face for track, face in tracks.items() if face is not None}


def pixel_box(image, rect):
    x, y, w, h = rect
    return (int(x * image.width), int(y * image.height),
            min(image.width, max(int(x * image.width) + 1, round((x+w)*image.width))),
            min(image.height, max(int(y * image.height) + 1, round((y+h)*image.height))))


def _measure_edges(record):
    if not record.thumbnail_png:
        return
    needed = [f for f in _tracks(record).values() if "merge_edge_rgb" not in f]
    if not needed:
        return
    try:
        with Image.open(BytesIO(record.thumbnail_png)) as src:
            image = src.convert("RGB")
        for face in needed:
            box = pixel_box(image, face["face_region"])
            if min(box[2] - box[0], box[3] - box[1]) < 20:
                continue
            # Compare the upper/lower and lateral seam, not the eyelid to be replaced.
            tile = np.asarray(image.crop(box).resize((12, 12), Image.Resampling.BOX), dtype=float) / 255.
            edges = [tile[:2], tile[-2:], tile[:, :2], tile[:, -2:]]
            face["merge_edge_rgb"] = [np.round(e.mean(axis=(0, 1)), 3).tolist() for e in edges]
    except (OSError, ValueError):
        return


def _center(face):
    x, y, w, h = face["face_region"]
    return (x+w/2, y+h/2)


def _compatible(base, donor, track, base_tracks, donor_tracks):
    a, b = base_tracks[track], donor_tracks[track]
    if (b.get("eye_status") != "OPEN" or b.get("validity") != "VALID" or
            b.get("manual_obstruction") not in (None, "", "FOREHEAD_HAIR")):
        return False
    required = ("pitch", "yaw", "face_width_px", "luma", "normalized_face_blur")
    if not all(measured(f.get(k)) for f in (a, b) for k in required):
        return False
    if (min(a["face_width_px"], b["face_width_px"]) < 50 or b["normalized_face_blur"] < .052
            or abs(a["yaw"]-b["yaw"]) > 10 or abs(a["pitch"]-b["pitch"]) > 8
            or abs(a["luma"]-b["luma"]) > .14):
        return False
    if any(b.get("visibility", {}).get(k) != "CLEAR" for k in ("left_eye", "right_eye", "nose", "mouth")):
        return False
    aedge = np.asarray(a.get("merge_edge_rgb", []))
    bedge = np.asarray(b.get("merge_edge_rgb", []))
    if aedge.shape != (4, 3) or bedge.shape != (4, 3) or not np.all(np.abs(aedge-bedge) <= .18):
        return False
    if any(not .78 <= b["face_region"][i]/a["face_region"][i] <= 1.28 for i in (2, 3)):
        return False
    anchors = set(base_tracks) & set(donor_tracks)
    if len(anchors) < 2:
        return False
    shifts = [(np.array(_center(donor_tracks[k])) - _center(base_tracks[k])) for k in anchors]
    translation = np.median(shifts, axis=0)
    # Refuse swapped positions, large camera movement, or independent movement
    # relative to other people. No face ordinal participates in the test.
    return (np.linalg.norm(translation) <= .075 and
            max(np.linalg.norm(delta - translation) for delta in shifts) <= .04 and
            max(dist(_center(base_tracks[k]), _center(donor_tracks[k])) for k in anchors) <= .10)


def assignment(base_face, donor_id, donor_face, origin):
    return {"target_face": str(base_face["face_id"]), "donor": donor_id,
            "donor_face": str(donor_face["face_id"]), "person": base_face.get("scene_person_id"),
            "target_crop": list(base_face["face_region"]), "donor_crop": list(donor_face["face_region"]),
            "source": origin}


def propose(records):
    usable = [r for r in records if r.status == "OK" and r.decision.override is not False]
    indexed = {r.asset.asset_id: _tracks(r) for r in usable}
    # With no clear defect or no verified identity, only manual assignment is available.
    if len(usable) < 2 or not any(len(t) >= 2 for t in indexed.values()):
        return None
    for rec in usable:
        _measure_edges(rec)
    def base_rank(rec):
        tracked = indexed[rec.asset.asset_id]
        quality = [f["normalized_face_blur"] for f in tracked.values() if measured(f.get("normalized_face_blur"))]
        return (rec.decision.override is True, sum(f.get("eye_status") == "OPEN" for f in tracked.values()),
                median(quality) if quality else 0, rec.sharpness or 0)
    base = max(sorted(usable, key=lambda r: r.asset.asset_id), key=base_rank)
    base_tracks = indexed[base.asset.asset_id]
    pairs = []
    for track, target in base_tracks.items():
        if (target.get("eye_status") != "CLOSED" and target.get("manual_obstruction")
                not in {"LEFT_HAIR", "RIGHT_HAIR", "HAND", "FLOWERS", "FOREGROUND"}):
            continue
        candidates = []
        for rec in usable:
            donors = indexed[rec.asset.asset_id]
            if rec is not base and track in donors and _compatible(base, rec, track, base_tracks, donors):
                candidates.append((donors[track]["normalized_face_blur"], rec.asset.asset_id, donors[track]))
        if candidates:
            _, donor_id, donor = max(candidates, key=lambda c: (c[0], c[1]))
            pairs.append(assignment(target, donor_id, donor, "MEASURED"))
    return {"base": base.asset.asset_id, "assignments": pairs} if pairs else None


def current_plan(records):
    return next((r.quality_evidence[PLAN] for r in records if r.quality_evidence.get(PLAN)), None)


def apply_plan(records, plan, *, manual):
    by_id = {r.asset.asset_id: r for r in records}
    protected = set()
    if plan:
        base = by_id.get(plan["base"])
        if not base or base.status != "OK" or not plan["assignments"]:
            raise ValueError("Thiếu ảnh nền hoặc mặt cần lấy.")
        protected.add(plan["base"])
        seen = set()
        for pair in plan["assignments"]:
            donor = by_id.get(pair["donor"])
            if (not donor or donor is base or donor.status != "OK" or pair["target_face"] in seen
                    or pair["target_face"] not in faces(base) or pair["donor_face"] not in faces(donor)):
                raise ValueError("Mã ảnh hoặc vùng mặt không còn hợp lệ.")
            if base.decision.override is False or donor.decision.override is False:
                raise ValueError("Ảnh đã khóa Bỏ. Hãy kiểm tra quyết định tay trước khi ghim.")
            seen.add(pair["target_face"])
            protected.add(pair["donor"])
        if manual:
            for key in protected:
                source = by_id[key]
                if PAIR not in source.quality_evidence:
                    continue
                pending = pending_pair(source)
                if (pending is None or set(pending) != protected
                        or any(pending_pair(by_id[member]) != pending for member in pending)):
                    raise ValueError("Kế hoạch phải giữ đúng hai ảnh đã ghim làm nguồn ghép.")
    for rec in records:
        evidence = rec.quality_evidence
        evidence.pop(PLAN, None)
        if manual:
            evidence[POLICY] = True
            evidence.pop(REQUESTED, None)
            evidence.pop(EXTERNAL, None)
            evidence.pop(SCOPE, None)
        if rec.asset.asset_id in protected or (pending_pair(rec) and rec.decision.override is True):
            evidence[PROTECT] = True
        else:
            evidence.pop(PROTECT, None)
    if manual and by_id:
        by_id[min(by_id)].quality_evidence[SCOPE] = sorted(by_id)
    if plan:
        evidence = by_id[plan["base"]].quality_evidence
        evidence[PLAN] = deepcopy(plan)
        if manual:
            # Keep the photographer's assignments across a reversible photo rejection.
            evidence[REQUESTED] = deepcopy(plan)


def protect_complementary_sources(records):
    active = current_plan(records)
    if any(r.quality_evidence.get(POLICY) for r in records):
        requested = next((r.quality_evidence[REQUESTED] for r in records
                          if r.quality_evidence.get(REQUESTED)), active)
        if requested is None:
            return
        by_id = {r.asset.asset_id: r for r in records}
        if not plan_ids(requested) <= by_id.keys():
            # The caller is recomputing just one newly split visual scene.
            # Cross-scene pins are reconciled together in their saved scope.
            return
        base = by_id[requested["base"]]
        # Older manual plans only stored the active assignments.
        base.quality_evidence[REQUESTED] = deepcopy(requested)
        pairs = [pair for pair in requested["assignments"]
                 if by_id[pair["donor"]].decision.override is not False]
        allowed = {**requested, "assignments": pairs} if pairs and base.decision.override is not False else None
        apply_plan(records, allowed, manual=False)
        return
    if not active and any(r.quality_evidence.get(PROTECT) or r.quality_evidence.get(EXTERNAL)
                          or pending_pair(r) for r in records):
        # Independent donor pins do not imply an automatically selected base.
        for r in records:
            q = r.quality_evidence
            if pending_pair(r):
                if r.decision.override is True:
                    q[PROTECT] = True
                else:
                    q.pop(PROTECT, None)
            elif q.get(PROTECT) or q.get(EXTERNAL):
                if r.decision.override is False:
                    q[EXTERNAL] = True
                    q.pop(PROTECT, None)
                else:
                    q[PROTECT] = True
        return
    apply_plan(records, propose(records), manual=False)


def _refresh_decisions(records, settings):
    from .scenes import refresh_scene_variants
    scenes = defaultdict(list)
    for rec in records:
        q = rec.quality_evidence
        scene_id = q.get("burst_v3", {}).get("scene_id")
        if scene_id:
            scenes[scene_id].append(rec)
        elif q.get(PROTECT):
            q.setdefault("merge_legacy_prior", rec.decision.auto_keep)
            rec.decision.auto_keep = True
        elif "merge_legacy_prior" in q:
            rec.decision.auto_keep = q.pop("merge_legacy_prior")
    for members in scenes.values():
        refresh_scene_variants(members, settings)


def plan_ids(plan):
    return {plan["base"], *(p["donor"] for p in plan["assignments"])}


def manual_scopes(records, *, include_pending=True):
    """Saved user plans and pending pairs remain addressable after regrouping."""
    scopes = {tuple(r.quality_evidence[SCOPE]) for r in records if r.quality_evidence.get(SCOPE)}
    known = {key for scope in scopes for key in scope}
    for r in records:
        q = r.quality_evidence
        plan = q.get(REQUESTED) or q.get(PLAN)
        if q.get(POLICY) and plan and plan["base"] not in known:
            scopes.add(tuple(sorted(plan_ids(plan))))
    if include_pending:
        pairs = Counter(pair for r in records if (pair := pending_pair(r)))
        scopes.update(pair for pair, count in pairs.items() if count == 2)
    return sorted(scopes)


def affected_scenes(records, changed_ids):
    """Include ordinary scene groups and manually paired, ungrouped legacy photos."""
    if not changed_ids:
        return
    saved = {key: ("manual", scope)
             for scope in manual_scopes(records, include_pending=False) for key in scope}
    groups = defaultdict(list)
    for r in records:
        rel = r.quality_evidence.get("burst_v3", {})
        if rel.get("state") == "PROVISIONAL":
            continue
        key = r.asset.asset_id
        scene = rel.get("scene_id") or r.decision.group_id
        scope = saved.get(key) or (("scene", scene) if scene else ("single", key))
        groups[scope].append(r)
    for rows in groups.values():
        if not any(r.asset.asset_id in changed_ids for r in rows):
            continue
        # Preserve historical classification unless an explicit retouch plan/pin exists.
        if any(r.quality_evidence.get(k) for r in rows for k in KEYS) or (
                len(rows) > 1 and any(r.quality_evidence.get("burst_v3") and len(_tracks(r)) >= 2 for r in rows)):
            yield rows


def reconcile_scene(records):
    before = [{k: r.quality_evidence[k] for k in KEYS if k in r.quality_evidence} for r in records]
    protect_complementary_sources(records)
    if all(prior == {k: r.quality_evidence[k] for k in KEYS if k in r.quality_evidence}
           for r, prior in zip(records, before)):
        return False
    return True


def stage_review_plans(records, staged, changed_ids, settings):
    """Stage all dependent scene rows inside the caller's optimistic review transaction."""
    by_id = {r.asset.asset_id: r for r in staged}
    rerank = {}
    for scope in affected_scenes(records, changed_ids):
        rows = [deepcopy(by_id.get(r.asset.asset_id, r)) for r in scope]
        if reconcile_scene(rows):
            rerank.update((r.asset.asset_id, r) for r in rows)
    if rerank:
        include_scene_peers(records, rerank, by_id)
        _refresh_decisions(rerank.values(), settings)
        from .delivery_context import stage_delivery_changes
        invalidated=stage_delivery_changes(records,list(rerank.values()),invalidate=True,existing=by_id.values())
        by_id.update((_r.asset.asset_id,_r) for _r in invalidated)
    return list(by_id.values()), bool(rerank)


def include_scene_peers(records, rerank, staged):
    scenes = {r.quality_evidence.get("burst_v3", {}).get("scene_id") for r in rerank.values()} - {None}
    for r in records:
        key = r.asset.asset_id
        if key not in rerank and r.quality_evidence.get("burst_v3", {}).get("scene_id") in scenes:
            rerank[key] = deepcopy(staged.get(key, r))


def save_plan(catalog, run_id, records, settings, plan=None, *, undo=False):
    """Persist pins, refreshed duplicate relationships and undo history atomically."""
    db = catalog.connection
    staged = deepcopy(list(records))
    ids = sorted(r.asset.asset_id for r in records)
    if not ids or len(ids) != len(set(ids)) or not run_id:
        raise ValueError("Chưa có nhóm ảnh của phiên đã lưu.")
    scope = json.dumps(ids, separators=(",", ":"))
    previous = {r.asset.asset_id: {k: deepcopy(r.quality_evidence[k]) for k in KEYS
                                  if k in r.quality_evidence} for r in records}
    with atomic_write(db):
        db.execute("""CREATE TABLE IF NOT EXISTS merge_history_v3(
                   id INTEGER PRIMARY KEY, run_id TEXT REFERENCES session_catalog(run_id) ON DELETE CASCADE,
                   scope TEXT, prior TEXT)""")
        if undo:
            row = db.execute("SELECT id,prior FROM merge_history_v3 WHERE run_id=? AND scope=? ORDER BY id DESC LIMIT 1",
                             (run_id, scope)).fetchone()
            if not row:
                raise ValueError("Chưa có lần sửa danh sách ghép để hoàn tác.")
            prior = json.loads(row["prior"])
            for r in staged:
                legacy_auto = r.quality_evidence.get("merge_legacy_prior")
                for k in KEYS:
                    r.quality_evidence.pop(k, None)
                r.quality_evidence.update(prior[r.asset.asset_id])
                if legacy_auto is not None:
                    r.decision.auto_keep = legacy_auto
            if any(r.quality_evidence.get(k) for r in staged for k in (PLAN, REQUESTED, PROTECT, EXTERNAL)):
                protect_complementary_sources(staged)
            db.execute("DELETE FROM merge_history_v3 WHERE id=?", (row["id"],))
        else:
            apply_plan(staged, plan, manual=True)
            db.execute("INSERT INTO merge_history_v3(run_id,scope,prior) VALUES(?,?,?)",
                       (run_id, scope, json.dumps(previous)))
        all_rows = catalog.load_run(run_id)
        rerank = {r.asset.asset_id: r for r in staged}
        include_scene_peers(all_rows, rerank, {})
        staged = list(rerank.values())
        _refresh_decisions(staged, settings)
        from .delivery_context import stage_delivery_changes
        staged=stage_delivery_changes(all_rows,staged,invalidate=True)
        old_revisions = {r.asset.asset_id: r.decision.revision for r in staged}
        for r in staged:
            r.decision.revision += 1
        catalog.update_decisions(run_id, staged, expected_revisions=old_revisions, persist_analysis=True)
    return staged


def read_upright(record, rects=()):
    path = record.asset.path
    from ..sources.raw_decoder import RAW_EXTENSIONS
    if path.suffix.lower() not in RAW_EXTENSIONS:
        with Image.open(path) as image:
            return ImageOps.exif_transpose(image).convert("RGB")
    from ..analysis import load_rgb
    image = Image.fromarray(load_rgb(path, max_side=0))
    if any(min(w*image.width, h*image.height) < 96 for _, _, w, h in rects):
        import rawpy
        with rawpy.imread(str(path)) as raw:
            image = Image.fromarray(raw.postprocess(use_camera_wb=True, no_auto_bright=True, output_bps=8))
    return image


def verify_family(record):
    paths = (record.asset.path, *record.asset.companions)
    now = capture_source_fingerprints(paths)
    if any(not record.source_fingerprints.get(str(p), {}).get("sha256") or
           now[str(p)]["sha256"] != record.source_fingerprints[str(p)]["sha256"] for p in paths):
        raise ValueError("Nguồn thiếu đối chứng hoặc đã đổi. Hãy phân tích lại.")
    return now


def export_plan(path, records):
    plan = current_plan(records)
    if not plan:
        raise ValueError("Chưa ghim danh sách ghép.")
    by_id = {r.asset.asset_id: r for r in records}
    ids = {plan["base"], *(p["donor"] for p in plan["assignments"])}
    if not ids <= by_id.keys() or any(not by_id[i].quality_evidence.get(PROTECT) or
                                     record_outcome(by_id[i]) is not True for i in ids):
        raise ValueError("Ảnh ghép đã đổi trạng thái. Kiểm tra nguồn đã ghim.")
    path = Path(path)
    if path.suffix.lower() != ".zip" or any(path.resolve() == p.resolve() for r in records
                                            for p in (r.asset.path, *r.asset.companions)):
        raise ValueError("Hãy chọn tệp ZIP riêng cho bàn giao.")
    manifest = {"schema": "otis-retouch-1", "base": plan["base"], "assignments": deepcopy(plan["assignments"]),
                "files": {}, "coordinates": "normalized upright [x,y,width,height]",
                "instructions": "Mở ảnh nền và ảnh cho mặt thành layer, Auto-Align rồi mask vùng đã chọn."}
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as output:
        temp = Path(output.name)
    try:
        with ZipFile(temp, "w", compression=ZIP_DEFLATED) as bundle:
            for key in sorted(ids):
                rec = by_id[key]
                fingerprints = verify_family(rec)
                manifest["files"][key] = [{"path": str(p), **fp} for p, fp in fingerprints.items()]
                jobs = []
                for i, pair in enumerate(manifest["assignments"]):
                    for role, owner in (("target", plan["base"]), ("donor", pair["donor"])):
                        if owner == key:
                            name = f"crops/{i+1:03d}-{role}.jpg"
                            jobs.append((pair[role+"_crop"], name))
                            pair[role+"_file"] = name
                image = read_upright(rec, [box for box, _ in jobs])
                for rect, name in jobs:
                    if not valid_rect(rect):
                        raise ValueError("Vùng crop không hợp lệ.")
                    stream = BytesIO()
                    image.crop(pixel_box(image, rect)).save(stream, "JPEG", quality=95)
                    bundle.writestr(name, stream.getvalue())
                verify_family(rec)
            bundle.writestr("retouch.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def merge_partners(records, record):
    """Return only sources of the exact reciprocal pair or active retouch plan."""
    asset_id = record.asset.asset_id
    records = tuple(records)
    if record.quality_evidence.get(PROTECT):
        for row in records:
            plan = row.quality_evidence.get(PLAN)
            if not plan:
                continue
            ids = plan_ids(plan)
            if asset_id in ids:
                partners = [source for source in records if source.asset.asset_id != asset_id
                            and source.asset.asset_id in ids and source.quality_evidence.get(PROTECT)]
                return sorted(partners, key=lambda source: source.asset.asset_id != plan["base"])
    pair = pending_pair(record)
    if pair is None:
        return []
    return [row for row in records if row.asset.asset_id != asset_id and pending_pair(row) == pair]
