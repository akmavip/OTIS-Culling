"""Opt-in V9 source proof. Geometry alone never confirms a person or an action."""
from __future__ import annotations

from math import atan2, degrees, hypot, isfinite, dist

import cv2
import numpy as np

from .moment_cache import compare_sources
from .moments import _read_preview, _in_frame_box, _center, _compare_regions, _image_agreement
from ..sources.fingerprints import FingerprintCancelled


def enabled(settings):
    from ..otis_profiles import delivery_enabled
    if delivery_enabled(settings):
        return True  # V9_PHASE2: keep P1/P2 independent of legacy compact cap.
    policy = getattr(settings, "decision_policy", None) or {}
    return (getattr(settings, "workflow_version", None) == 3
            and policy.get("policy_version") == 1
            and type(policy.get("v9_recipe_version")) is int
            and policy["v9_recipe_version"] == 1
            and policy.get("variant_policy_version", 0) == 0)


def cancelled(check):
    if check and check():
        raise FingerprintCancelled()


def safe_pair(a, b, seconds):
    if a.asset.root != b.asset.root or a.asset.path.parent != b.asset.path.parent:
        return False
    for r in (a, b):
        if (r.status != "OK" or r.asset.media_type == "RAW" or r.asset.companions
                or r.asset.pair_conflict or r.asset.timestamp_confidence not in {"EXIF", "PROVIDED"}
                or type(r.asset.captured_at) not in (int,float) or not isfinite(r.asset.captured_at) or r.asset.captured_at <= 0
                or r.quality_evidence.get("source_requires_reanalysis")
                or r.quality_evidence.get("merge_protected")
                or "PAIR_CONFLICT" in r.decision.issues
                or "METRICS_CACHE_STALE_REANALYZE" in r.diagnostics
                or r.quality_evidence.get("variant_observation", {}).get("status") != "MEASURED"):
            return False
    return abs(a.asset.captured_at - b.asset.captured_at) <= seconds


def _regions(record):
    faces = record.face_evidence.get("face_observations", ())
    if not isinstance(faces, (tuple, list)) or not faces or len(faces) != record.face_count:
        return None
    boxes = tuple(_in_frame_box(f.get("face_region")) for f in faces)
    people = record.quality_evidence.get("variant_observation", {}).get("people", ())
    bodies = tuple((_in_frame_box(p.get("region")), p.get("face_index")) for p in people)
    if any(b is None for b in boxes) or any(b is None for b, _ in bodies) or not bodies:
        return None
    return boxes, bodies


def _resize(rgb):
    h, w = rgb.shape[:2]
    f = min(1., 450 / max(h, w))
    return cv2.resize(rgb, (max(1, round(w*f)), max(1, round(h*f))), interpolation=cv2.INTER_AREA)


def _alignment(left, right, *, zoom, episode=False):
    from .burst import _framing_affine

    left, right = _resize(left), _resize(right)
    gray = [cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) for im in (left, right)]
    result = _framing_affine(*gray, reprojection=3.)
    if result is None:
        return None
    matrix, count, ratio = result
    scale = hypot(*matrix[:, 0])
    angle = degrees(atan2(matrix[1, 0], matrix[0, 0]))
    if count < 120 or ratio < .40 or abs(angle) > 4 or not .5 <= scale <= 2:
        return None
    inverse = cv2.invertAffineTransform(matrix)
    def warp(a, b, mat):
        h, w = b.shape[:2]
        aligned = cv2.warpAffine(a, mat, (w, h))
        support = cv2.warpAffine(np.ones(a.shape[:2], np.float32), mat, (w, h)) >= 1.0-1e-6
        return aligned, support
    aligned, support = warp(left, right, matrix)
    reverse, reverse_support = warp(right, left, inverse)
    if min(support.mean(), reverse_support.mean()) < (.70 if episode else .45 if zoom else .85):
        return None
    lh, lw = left.shape[:2]
    rh, rw = right.shape[:2]
    delta = matrix[:, :2] @ np.array([lw/2, lh/2]) + matrix[:, 2] - np.array([rw/2, rh/2])
    if zoom and .89 <= scale <= 1.12 and hypot(delta[0]/rw, delta[1]/rh) < .06:
        return None
    if episode:
        if not .70 <= scale <= 1.45:
            return None
    elif not zoom and not .88 <= scale <= 1.14:
        return None
    return left, right, matrix, inverse, aligned, support, reverse, reverse_support


def _mapped_center(box, source, target, matrix):
    x, y = _center(box)
    sh, sw = source.shape[:2]
    th, tw = target.shape[:2]
    return (matrix[:, :2] @ (x*sw, y*sh) + matrix[:, 2]) / (tw, th)


def _region_agrees(aligned, target, support, box, *, corr, residual):
    h, w = support.shape
    x, y, bw, bh = box
    region = np.s_[round(y*h):round((y+bh)*h), round(x*w):round((x+bw)*w)]
    if not support[region].size or not support[region].all():
        return False
    metrics = _compare_regions(aligned, target, (box, box))
    return bool(metrics and metrics[0] >= corr and metrics[1] <= residual)


def _zoom_measure(left, right, faces_a, bodies_a, faces_b, bodies_b):
    result = _alignment(left, right, zoom=True)
    if result is None:
        return False
    left, right, matrix, inverse, aligned, support, reverse, reverse_support = result
    agreement = _image_agreement(aligned, right, 4, support)
    if not agreement or agreement[0] < .90 or agreement[1] < .72 or agreement[2] > 18 or agreement[3]:
        return False
    # At least one face-associated body must correspond. A face on a framed
    # photograph is not proof that the live subjects correspond.
    associated_a = [faces_a[i] for _, i in bodies_a if type(i) is int and 0 <= i < len(faces_a)]
    associated_b = [faces_b[i] for _, i in bodies_b if type(i) is int and 0 <= i < len(faces_b)]
    if not associated_a or len(associated_a) != len(associated_b):
        return False
    targets = []
    for box in associated_a:
        point = _mapped_center(box, left, right, matrix)
        matches = [i for i, other in enumerate(associated_b) if dist(point, _center(other)) < .035]
        if len(matches) != 1 or matches[0] in targets:
            return False
        targets.append(matches[0])
    # Compare the original pixels in each detected region, in both directions;
    # a missed face detection can be harmless only when the source ROI agrees.
    for first, second, mask, faces, bodies in (
            (aligned, right, support, faces_b, bodies_b),
            (reverse, left, reverse_support, faces_a, bodies_a)):
        if not all(_region_agrees(first, second, mask, box, corr=.85, residual=36) for box in faces):
            return False
        if not all(_region_agrees(first, second, mask, box, corr=.80, residual=40) for box, _ in bodies):
            return False
    return True


def zoom_scene(a, b, should_cancel=None):
    cancelled(should_cancel)
    if not safe_pair(a, b, 5.):
        return False
    regions = [_regions(r) for r in (a, b)]
    if any(x is None for x in regions):
        return False
    try:
        proof = compare_sources(a, b, _read_preview, _zoom_measure, *regions[0], *regions[1])
    except (cv2.error, ValueError, TypeError):
        proof = False
    cancelled(should_cancel)
    return proof is True


def _face_pairs(left, right, matrix, inverse, boxes_a, boxes_b):
    if len(boxes_a) != len(boxes_b):
        return None
    pairs = []
    for i, box in enumerate(boxes_a):
        point = _mapped_center(box, left, right, matrix)
        matches = [j for j, other in enumerate(boxes_b)
                   if dist(point, _center(other)) < min(.035, other[2]/2)]
        if len(matches) != 1:
            return None
        j = matches[0]
        if dist(_mapped_center(boxes_b[j], right, left, inverse), _center(box)) >= min(.035, box[2]/2):
            return None
        pairs.append((i,j))
    return pairs if len({j for _,j in pairs}) == len(pairs) else None


def _body_roi(aligned, target, support, box):
    if _region_agrees(aligned,target,support,box,corr=.90,residual=32):
        return True
    h,w = support.shape
    x,y,bw,bh = box
    sl = np.s_[round(y*h):round((y+bh)*h),round(x*w):round((x+bw)*w)]
    a,b = aligned[sl],target[sl]
    if min(a.shape[:2]) < 20 or not support[sl].all():
        return False
    factor = max(1.,80/min(a.shape[:2]))
    size = (round(a.shape[1]*factor),round(a.shape[0]*factor))
    agreement = _image_agreement(cv2.resize(a,size),cv2.resize(b,size),4)
    return bool(agreement and agreement[0]>=.90 and agreement[1]>=.65
                and agreement[2]<=12 and not agreement[3])


def _body_measure(left, right, faces_a, bodies_a, hands_a, edges_a,
                  faces_b, bodies_b, hands_b, edges_b):
    original_a,original_b = left,right
    aligned_result = _alignment(left,right,zoom=False)
    if aligned_result is None:
        return None
    left,right,m,inv,aligned,support,reverse,reverse_support = aligned_result
    agreement = _image_agreement(aligned,right,4,support)
    if not agreement or agreement[0]<.94 or agreement[1]<.85 or agreement[2]>12 or agreement[3]:
        return None
    pairs = _face_pairs(left,right,m,inv,faces_a,faces_b)
    if pairs is None:
        return None
    for i,j in pairs:
        for first,second,boxes in ((original_a,original_b,(faces_a[i],faces_b[j])),
                                   (original_b,original_a,(faces_b[j],faces_a[i]))):
            metrics = _compare_regions(first,second,boxes)
            if not metrics or metrics[0]<.90 or metrics[1]>30:
                return None
    for first,second,mask,bodies,hands,edges in (
            (aligned,right,support,bodies_b,hands_b,edges_b),
            (reverse,left,reverse_support,bodies_a,hands_a,edges_a)):
        if not all(_body_roi(first,second,mask,box) for box,_ in bodies):
            return None
        if not all(_region_agrees(first,second,mask,box,corr=.90,residual=30) for box in hands+edges):
            return None
    return tuple(pairs)


def body_count_recovery(a,b,settings,should_cancel=None):
    from ..analysis import hamming_distance256
    from .scenes import KEY
    from .burst import significant_change, _subjects
    from .variants import _identity
    cancelled(should_cancel)
    if not enabled(settings) or not safe_pair(a,b,min(2.,settings.decision_policy["params"].get("burst_gap_s",2.))):
        return False
    scene = a.quality_evidence.get(KEY,{}).get("scene_id")
    if not scene or scene != b.quality_evidence.get(KEY,{}).get("scene_id"):
        return False
    if (a.face_count != b.face_count or a.face_count<2 or not a.phash or not b.phash
            or hamming_distance256(a.phash,b.phash)>48 or not a.color_signature or not b.color_signature
            or len(a.color_signature)!=len(b.color_signature) or dist(a.color_signature,b.color_signature)>12):
        return False
    regions = [_regions(r) for r in (a,b)]
    if any(x is None for x in regions) or len(regions[0][1])==len(regions[1][1]):
        return False
    args = []
    for record,(faces,bodies) in zip((a,b),regions):
        if record.decision.override is not None:
            return False
        # Never clear or bypass confirmed edge evidence. Suspect regions need
        # their own independent pixel proof; no evidence means abstain.
        edges = record.quality_evidence.get("edge_regions",[])
        if any(e.get("status")!="SUSPECT" for e in edges) or ("EDGE_INTRUDER" in record.decision.issues and not edges):
            return False
        edge_boxes = tuple(_in_frame_box(e.get("box")) for e in edges)
        hands = tuple(_in_frame_box(h.get("region")) for p in record.quality_evidence["variant_observation"]["people"]
                      for h in (p.get("hands") or {}).values())
        if any(x is None for x in edge_boxes+hands):
            return False
        if any(type(i) is not int or not 0<=i<len(faces) for _,i in bodies):
            return False
        args.extend((faces,bodies,hands,edge_boxes))
    try:
        pairs = compare_sources(a,b,_read_preview,_body_measure,*args)
    except (cv2.error,ValueError,TypeError):
        return False
    cancelled(should_cancel)
    if pairs is None:
        return False
    obs = [r.face_evidence["face_observations"] for r in (a,b)]
    for i,j in pairs:
        f,g = obs[0][i],obs[1][j]
        if (f.get("match_confidence")==g.get("match_confidence")=="HIGH"
                and f.get("scene_person_id")!=g.get("scene_person_id")):
            return False
        if {f.get("eye_status"),g.get("eye_status")}=={"OPEN","CLOSED"}:
            return False
        for field,limit in (("yaw",25.),("pitch",15.),("smile",.40)):
            x,y = f.get(field),g.get(field)
            if isinstance(x,(int,float)) and isinstance(y,(int,float)) and abs(x-y)>limit:
                return False
    # Check meaningful motion in bodies detected in both photos as well.
    sa,sb = _subjects(a),_subjects(b)
    ids = {_identity(a,p) for p in sa} & {_identity(b,p) for p in sb} - {None}
    if ids and significant_change(a,b,subjects=([p for p in sa if _identity(a,p) in ids],
                                                 [p for p in sb if _identity(b,p) in ids])) is not None:
        return False
    return True


def _episode_measure(left,right,faces_a,bodies_a,hands_a,faces_b,bodies_b,hands_b,wide,body_change):
    orig_a,orig_b = left,right
    result = _alignment(left,right,zoom=False,episode=True)
    if result is None:
        return None
    left,right,m,inv,aligned,support,reverse,reverse_support = result
    if wide and not .88 <= hypot(*m[:,0]) <= 1.14:
        return None
    for first,second,mask in ((aligned,right,support),(reverse,left,reverse_support)):
        agreement = _image_agreement(first,second,4,mask)
        if not agreement or agreement[0]<.90 or agreement[1]<.55 or agreement[2]>18 or agreement[3]:
            return None
    pairs = _face_pairs(left,right,m,inv,faces_a,faces_b)
    if pairs is None:
        return None
    if {dict(pairs).get(i) for _,i in bodies_a}!={i for _,i in bodies_b}:
        return None
    for i,j in pairs:
        for first,second,boxes in ((orig_a,orig_b,(faces_a[i],faces_b[j])),
                                   (orig_b,orig_a,(faces_b[j],faces_a[i]))):
            metric = _compare_regions(first,second,boxes)
            if not metric or metric[0]<.80 or metric[1]>42:
                return None
    if body_change and not (hands_a or hands_b):
        return None
    for first,second,mask,bodies,hands in (
            (aligned,right,support,bodies_b,hands_b),(reverse,left,reverse_support,bodies_a,hands_a)):
        if not all(_region_agrees(first,second,mask,box,corr=.80,residual=46) for box,_ in bodies):
            return None
        # A detector-only wrist change may be benign if the actual hand pixels
        # agree strongly. A meaningful new gesture is not compactable.
        if not all(_region_agrees(first,second,mask,box,corr=.90,residual=25) for box in hands):
            return None
    return tuple(pairs)


def episode_pair(a,b,settings,should_cancel=None):
    from .burst import significant_change
    from .scenes import KEY
    cancelled(should_cancel)
    # Fit one deterministic affine, then verify image and ROIs in both directions.
    # Re-fitting in reverse introduces independent RANSAC sampling noise.
    if (a.asset.captured_at or 0,a.asset.asset_id) > (b.asset.captured_at or 0,b.asset.asset_id):
        a,b=b,a
    if not safe_pair(a,b,8.) or not enabled(settings):
        return False
    scene=a.quality_evidence.get(KEY,{}).get("scene_id")
    if not scene or scene!=b.quality_evidence.get(KEY,{}).get("scene_id"):
        return False
    if (not a.phash or not b.phash or not a.color_signature or not b.color_signature
            or len(a.color_signature)!=len(b.color_signature) or dist(a.color_signature,b.color_signature)>24):
        return False
    change=significant_change(a,b)
    if change and (change.region!="body" or change.person is None):
        return False
    regions=[_regions(r) for r in (a,b)]
    if any(x is None for x in regions) or len(regions[0][1])!=len(regions[1][1]):
        return False
    args=[]
    for record,(faces,bodies) in zip((a,b),regions):
        if record.quality_evidence.get("edge_regions") or {"EDGE_INTRUDER","FACE_REGION_UNCERTAIN","FACE_NOT_VISIBLE"} & record.decision.issues:
            return False
        if record.quality_evidence.get(KEY,{}).get("review_conflict"):
            return False
        indices=[i for _,i in bodies]
        if any(type(i) is not int or not 0<=i<len(faces) for i in indices) or len(set(indices))!=len(indices):
            return False
        people=record.quality_evidence["variant_observation"]["people"]
        hands=tuple(_in_frame_box(h.get("region")) for p in people
                    for h in (p.get("hands") or {}).values())
        if any(h is None for h in hands):
            return False
        if change:
            # When shoulder normalization exaggerates wrist motion, check the
            # actual image around absolute wrist coordinates (face-scaled).
            # Every body must have a measured wrist in both frames.
            wrist_boxes=[]
            for person in people:
                wrists=person.get("wrists") or {}
                if not wrists:
                    return False
                fw,fh=faces[person["face_index"]][2:]
                for point in wrists.values():
                    if not isinstance(point,(list,tuple)) or len(point)!=2:
                        return False
                    x,y=point
                    w,h=fw*.65,fh*.65
                    wrist_boxes.append(_in_frame_box((x-w/2,y-h/2,w,h)))
            if any(box is None for box in wrist_boxes):
                return False
            hands+=tuple(wrist_boxes)
        args.extend((faces,bodies,hands))
    try:
        pairs=compare_sources(a,b,_read_preview,_episode_measure,*args,
                             bool(settings.decision_policy["params"].get("keep_wide_and_close")),bool(change))
    except (cv2.error,ValueError,TypeError):
        return False
    cancelled(should_cancel)
    if pairs is None:
        return False
    obs=[r.face_evidence["face_observations"] for r in (a,b)]
    associated={i for _,i in regions[0][1]}
    if change:
        wrists_by_face = [{p["face_index"]: set((p.get("wrists") or {}))
                           for p in rec.quality_evidence["variant_observation"]["people"]}
                          for rec in (a,b)]
        if any(wrists_by_face[0].get(i) != wrists_by_face[1].get(j)
               for i,j in pairs if i in associated):
            return False
    for i,j in pairs:
        f,g=obs[0][i],obs[1][j]
        if i in associated:
            if (f.get("match_confidence")!="HIGH" or g.get("match_confidence")!="HIGH"
                    or not f.get("scene_person_id") or f["scene_person_id"]!=g.get("scene_person_id")):
                return False
            if {f.get("eye_status"),g.get("eye_status")}=={"OPEN","CLOSED"}:
                return False
            for field,limit in (("yaw",25.),("pitch",15.),("smile",.40)):
                x,y=f.get(field),g.get(field)
                if isinstance(x,(int,float)) and isinstance(y,(int,float)) and abs(x-y)>limit:
                    return False
        elif f.get("match_confidence")==g.get("match_confidence")=="HIGH" and f.get("scene_person_id")!=g.get("scene_person_id"):
            return False
    return True
