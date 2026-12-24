"""Measure body and hand geometry from upright source crops using pinned MediaPipe tasks."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from threading import local

import cv2
import numpy as np

from .installed import file_identity, model_directory
from .spatial_group import _valid_box

MODELS = {'pose_landmarker_lite.task':'59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a',
          'hand_landmarker.task':'fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1'}
_worker = local()


def model_paths():
    root = model_directory()
    return [root / name for name in MODELS]


def model_identity():
    # Checkpoint namespace changes when the studio installs/replaces a task bundle.
    return [file_identity(path) for path in model_paths()]


def _unit_points(points):
    return np.array([(p.x, p.y) for p in points], dtype=float)


def _summary(rgb):
    small = cv2.resize(rgb, (32,32), interpolation=cv2.INTER_AREA)
    luminance = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    edge = np.abs(cv2.Laplacian(luminance,cv2.CV_16S)).clip(0,255).astype(np.uint8)
    texture = cv2.resize(edge, (32,32), interpolation=cv2.INTER_AREA)
    return b64encode(np.dstack((small,texture)).tobytes()).decode('ascii')


def _source_rgb(record, preview, frame_lease=None):
    from ..analysis import RAW_EXTENSIONS, load_rgb
    path = record.asset.path
    if path.suffix.lower() in RAW_EXTENSIONS:
        from ..diagnostics.timing import measure_call
        if frame_lease is not None and getattr(frame_lease,"raw",False):
            full=frame_lease.get(path)
            if full is None:
                raise ValueError("RAW_FULL_SOURCE_UNAVAILABLE")
        else:
            def decode():
                import rawpy
                with rawpy.imread(str(path)) as raw:
                    return raw.postprocess(use_camera_wb=True,no_auto_bright=True,output_bps=8,output_color=rawpy.ColorSpace.sRGB)
            full=measure_call("V11_RAW_SENSOR_DECODE",decode)
    else:
        full = frame_lease.get(path) if frame_lease is not None else None
        if full is None:
            if frame_lease is not None and getattr(frame_lease, "attempted", False):
                # PR-04: the guarded lease already tried this exact frame;
                # a second unguarded full decode is pure duplicate work
                # (and would bypass its fingerprint check).
                raise ValueError("FULL_SOURCE_UNAVAILABLE")
            full = load_rgb(path, max_side=0)
    h,w = full.shape[:2]
    if abs((w/h) / (preview.shape[1]/preview.shape[0]) - 1) > .015:
        raise ValueError('FULL_SOURCE_ORIENTATION_UNCERTAIN')
    return full


class VariantAnalyzer:
    def __init__(self):
        self.pose = self.hand = None
        self.problem = None
        try:
            weights = []
            for path in model_paths():
                try:
                    data = path.read_bytes()
                except OSError as exc:
                    self.problem = f"VARIANT_MODEL_UNAVAILABLE:{type(exc).__name__}:{path.name}"
                    return
                if sha256(data).hexdigest() != MODELS[path.name]:
                    self.problem = f"VARIANT_MODEL_UNAVAILABLE:MODEL_DIGEST_MISMATCH:{path.name}"
                    return
                weights.append(data)
            pose, hand = weights
            import mediapipe as mp
            self.mp = mp
            vision = mp.tasks.vision
            self.pose = vision.PoseLandmarker.create_from_options(vision.PoseLandmarkerOptions(
                base_options=mp.tasks.BaseOptions(model_asset_buffer=pose),num_poses=12,
                min_pose_detection_confidence=.55, min_pose_presence_confidence=.55))
            self.hand = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
                base_options=mp.tasks.BaseOptions(model_asset_buffer=hand),num_hands=2,
                min_hand_detection_confidence=.55,min_hand_presence_confidence=.55))
        except Exception as exc:
            self.close()
            self.problem = 'VARIANT_MODEL_UNAVAILABLE:' + type(exc).__name__

    def close(self):
        for task in (self.pose,self.hand):
            if task is not None:
                task.close()
        self.pose = self.hand = None

    def image(self, rgb):
        return self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))

    def _person(self, landmarks, width, height, faces):
        xy = _unit_points(landmarks)
        pts = xy * [width,height]
        visible = {i for i,p in enumerate(landmarks) if p.visibility >= .55 and p.presence >= .55
                   and np.isfinite(pts[i]).all() and np.all((xy[i]>=0) & (xy[i]<=1))}
        if not {11,12}.issubset(visible):
            return None
        shoulder = np.linalg.norm(pts[11]-pts[12])
        if shoulder < 18:
            return None
        center = (pts[11]+pts[12])/2
        head = xy[0] if 0 in visible else None
        anchors = [xy[i] for i in (0, 7, 8) if i in visible]
        best, best_distance = None, None
        if anchors:
            ax = sum(p[0] for p in anchors) / len(anchors)
            ay = sum(p[1] for p in anchors) / len(anchors)
            for i, face in enumerate(faces):
                box = face.get('face_region')
                if not _valid_box(box):
                    continue
                x, y, w, h = box
                cx, cy = x + w / 2, y + h / 2
                if all(abs(px - cx) <= .75 * w and abs(py - cy) <= .75 * h for px, py in anchors):
                    distance = ((ax - cx) ** 2 + (ay - cy) ** 2) ** .5
                    if best is None or distance < best_distance:
                        best, best_distance = i, distance
        corners = xy[sorted(visible)]
        lo, hi = corners.min(axis=0), corners.max(axis=0)
        span = hi-lo
        region = [*lo,*span]
        return dict(center=(center/[width,height]).round(5).tolist(), shoulder_px=float(shoulder),
                    head=head.round(5).tolist() if head is not None else None, region=[round(float(x),5) for x in region],
                    face_index=best, orientation=("FRONT_SUPPORTED" if best is not None and
                                 faces[best].get("validity") == "VALID" and faces[best].get("head_direction") == "FRONT"
                                 else "UNKNOWN"),
                    head_visible_indices=sorted(visible.intersection(range(11))),
                    edge_landmarks=[dict(index=i,point=xy[i].round(6).tolist(),
                                         visibility=float(p.visibility),presence=float(p.presence))
                                    for i,p in enumerate(landmarks)
                                    if p.visibility>=.55 and p.presence>=.55 and np.isfinite(xy[i]).all()
                                    and np.any((xy[i]<0)|(xy[i]>1))],
                    back_view=not any(i in visible for i in (0, 2, 5)),  # legacy raw visibility flag, not orientation
                    pose={str(i):((pts[i]-center)/shoulder).round(4).tolist() for i in (0,11,12,13,14,15,16,23,24,25,26,27,28) if i in visible},
                    wrists={s:xy[j].round(5).tolist() for s,j in [('left',15),('right',16)] if j in visible},hands={})

    def _hand(self, rgb, wrist, width_ratio, all_wrists):
        h,w = rgb.shape[:2]
        wk = np.array(wrist)*[w,h]
        radius = max(22,round(width_ratio*w*.55))
        low = np.clip(np.floor(wk-radius).astype(int),[0,0],[w,h])
        hi = np.clip(np.ceil(wk+radius).astype(int),[0,0],[w,h])
        crop = rgb[low[1]:hi[1],low[0]:hi[0]]
        if min(crop.shape[:2]) < 28:
            return None
        from ..diagnostics.timing import measure_call
        hand_image=measure_call("V11_HAND_PREPROCESS",self.image,crop)
        result = measure_call("HAND_LANDMARKER",self.hand.detect,hand_image)
        candidates = []
        for landmarks in result.hand_landmarks:
            points = _unit_points(landmarks)*(hi-low)+low
            hand_wrist = points[0]
            distances = sorted(np.linalg.norm(hand_wrist-np.array(q)*[w,h]) for q in all_wrists)
            distance = np.linalg.norm(hand_wrist-wk)
            if not distances or distance > .45*radius or distance > distances[0]+.01:
                continue
            if len(distances)>1 and distances[1]-distances[0] < .18*radius:
                continue
            palm = np.linalg.norm(points[9]-points[0])
            if palm < 13 or not np.isfinite(points).all() or np.any(points < low+1) or np.any(points >= hi-1):
                continue
            start = points.min(axis=0)/[w,h]
            length = points.max(axis=0)/[w,h] - start
            candidates.append(dict(shape=((points-points[0])/palm).round(4).tolist(),
                                   region=np.r_[start,length].round(5).tolist(),palm_px=round(palm,1)))
        return candidates[0] if len(candidates)==1 else None

    def measure(self, record, rgb, *, frame_lease=None):
        if self.problem:
            return dict(version=1,status='UNAVAILABLE',people=[],diagnostic=self.problem)
        try:
            h,w = rgb.shape[:2]
            from ..diagnostics.timing import measure_call
            pose_image=measure_call("V11_POSE_PREPROCESS",self.image,rgb)
            result = measure_call("POSE_LANDMARKER",self.pose.detect,pose_image)
            people = measure_call("V11_POSE_POSTPROCESS",lambda:[self._person(lm,w,h,record.face_evidence.get('face_observations',[])) for lm in result.pose_landmarks])
            incomplete = None in people or len(people) >= 12
            people = [p for p in people if p is not None]
            wrists = [xy for p in people for xy in p['wrists'].values()]
            for p in people:
                states = p["hand_state"] = {"left": "unknown", "right": "unknown"}
                # _person records confident off-frame joints separately.
                positions = dict(p["wrists"])
                for edge in p.get("edge_landmarks", ()):
                    if edge["index"] in (15, 16):
                        positions["left" if edge["index"] == 15 else "right"] = edge["point"]
                for side, xy in positions.items():
                    ratio = p["shoulder_px"] / w
                    radius = max(22, round(p["shoulder_px"] * .55))
                    x, y = xy[0] * w, xy[1] * h
                    # Only disregard a wrist if the entire expected crop is out of frame.
                    if x + radius < 0 or x - radius >= w or y + radius < 0 or y - radius >= h:
                        states[side] = "outside"
                        continue
                    if side not in p["wrists"]:
                        continue
                    hand = self._hand(rgb, xy, ratio, wrists)
                    if hand and hand["palm_px"] >= 19:
                        p["hands"][side] = hand
                        states[side] = "measured"
            # Overlapping crops must not award the same detection to two owners.
            owners = [(p, side, hand["region"]) for p in people
                      for side, hand in p["hands"].items() if "region" in hand]
            for i, (p, side, box) in enumerate(owners):
                for q, other, region in owners[:i]:
                    x, y, bw, bh = box
                    u, v, rw, rh = region
                    overlap = max(0, min(x+bw, u+rw)-max(x, u)) * max(0, min(y+bh, v+rh)-max(y, v))
                    if overlap > .5 * min(bw*bh, rw*rh):
                        for owner, key in ((p, side), (q, other)):
                            owner["hands"].pop(key, None)
                            owner["hand_state"][key] = "ambiguous"
            return dict(version=1,status='UNKNOWN' if incomplete else 'MEASURED',people=people,
                        frame=_summary(rgb),size=[w,h],high_resolution_attempted=False)
        except Exception as exc:
            return dict(version=1,status='UNKNOWN',people=[],diagnostic='VARIANT_EVIDENCE_FAILED:'+type(exc).__name__)


def measure_variants(record, rgb, *, should_cancel=None, frame_lease=None):
    ident = model_identity()
    if getattr(_worker,'identity',None) != ident:
        close_variant_worker()
        _worker.analyzer = VariantAnalyzer()
        _worker.identity = ident
    observation = (_worker.analyzer.measure(record,rgb) if frame_lease is None
                   else _worker.analyzer.measure(record,rgb,frame_lease=frame_lease))
    from .body_edge_mask import match_body_edge_components, needs_body_edge_mask
    if needs_body_edge_mask(observation):
        if should_cancel is not None and should_cancel():
            from ..sources.fingerprints import FingerprintCancelled
            raise FingerprintCancelled()
        from .face_parsing import FaceParser
        if getattr(_worker, "body_edge_parser", None) is None:
            _worker.body_edge_parser = FaceParser()
        try:
            labels = _worker.body_edge_parser.frame_labels(rgb)
            if labels is not None:
                observation["body_edge_mask"] = match_body_edge_components(labels, observation["people"])
            elif _worker.body_edge_parser.status == "INFERENCE_ERROR":
                record.diagnostics.append("BODY_EDGE_MASK_FAILED:INFERENCE_ERROR")
        except (ValueError, RuntimeError, cv2.error) as exc:
            record.diagnostics.append("BODY_EDGE_MASK_FAILED:" + type(exc).__name__)
    record.quality_evidence['variant_observation'] = observation
    if observation.get('diagnostic'):
        record.diagnostics.append(observation['diagnostic'])


def close_variant_worker():
    analyzer = getattr(_worker,'analyzer',None)
    if analyzer is not None:
        analyzer.close()
        del _worker.analyzer
    _worker.identity = None
    _worker.body_edge_parser = None
