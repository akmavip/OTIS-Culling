"""Bounded, upright face measurements retained for local scene comparison."""
from __future__ import annotations

import base64
from io import BytesIO
from math import dist, isfinite

import numpy as np
from PIL import Image

from ..media.face_evidence import measure_upright_roi


def _patch(rgb, box, *, pad=0):
    if box is None:
        return None
    x, y, w, h = box
    height, width = rgb.shape[:2]
    dx, dy = w * pad, max(h, w * .30) * pad
    left = max(0, int((x - dx) * width))
    top = max(0, int((y - dy) * height))
    right = min(width, int(np.ceil((x + w + dx) * width)))
    bottom = min(height, int(np.ceil((y + h + dy) * height)))
    return rgb[top:bottom, left:right] if right > left and bottom > top else None


def _signature(rgb, size):
    tiny = Image.fromarray(rgb).resize(size, Image.Resampling.BOX)
    return np.asarray(tiny).reshape(-1).tolist()


def _iris_position(lids, iris):
    # Work in a roll-corrected coordinate system defined by the two corners.
    left, right = sorted((lids[0], lids[3]), key=lambda p: p[0])
    dx, dy = right[0] - left[0], right[1] - left[1]
    width = dist(left, right)
    if width < 10:
        return None
    def project(p):
        x, y = p[0] - left[0], p[1] - left[1]
        return (x*dx + y*dy) / width, (y*dx - x*dy) / width
    iris_x, iris_y = project(iris)
    def lid_height(first, second):
        (x1,y1), (x2,y2) = sorted((project(lids[first]), project(lids[second])))
        if x2 - x1 < 1:
            return (y1 + y2) / 2
        weight = max(0., min(1., (iris_x - x1) / (x2 - x1)))
        return y1 + weight * (y2 - y1)
    top, bottom = lid_height(1,2), lid_height(5,4)
    if bottom - top < max(3.5, width*.10):
        return None
    return iris_x/width, (iris_y-top)/(bottom-top)


def estimate_eye_gaze(eyes, head):
    if head != "FRONT":
        return "UNKNOWN"
    locations = [_iris_position(lids, iris) for lids, iris in eyes]
    if len(locations) != 2 or any(p is None for p in locations):
        return "UNKNOWN"
    (x1,y1), (x2,y2) = locations
    if (not all(0 <= x <= 1 for x in (x1,x2)) or not all(-.1 <= y <= 1.10 for y in (y1,y2))
            or abs(x1-x2) > .17 or abs(y1-y2) > .20):
        return "UNKNOWN"
    if min(y1,y2) >= .68:
        return "DOWN"
    if not all(.28 <= y <= .62 for y in (y1,y2)):
        return "UNKNOWN"
    if max(x1,x2) < .38 or min(x1,x2) > .62:
        return "SIDE"
    if all(.42 <= x <= .58 for x in (x1,x2)):
        return "CAMERA"
    return "UNKNOWN"


def measure_face(rgb, pts, left_points, right_points, box, yaw, pitch):
    """Texture and visibility are evidence of readable detail, never an object label."""
    size = (rgb.shape[1], rgb.shape[0])
    region_points = {
        "left_eye": left_points, "right_eye": right_points,
        "nose": [pts[i] for i in (1, 4, 98, 327, 168)],
        "mouth": [pts[i] for i in (61, 291, 0, 17)],
    }
    boxes, visibility, signatures = {}, {}, {}
    for name, points in region_points.items():
        region = measure_upright_roi(points, image_size=size)
        boxes[name] = region
        patch = _patch(rgb, region, pad=.35)
        readable = patch is not None and min(patch.shape[:2]) >= 4
        if readable:
            gray = np.asarray(Image.fromarray(patch).convert("L"))
            readable = gray.std() >= 6 and (gray > 6).mean() > .25 and (gray < 249).mean() > .25
            signatures[name] = _signature(patch, (4, 3))
        if name.endswith("eye"):
            readable = readable and dist(points[0], points[3]) >= 10
        visibility[name] = "CLEAR" if readable else "UNCERTAIN"

    head = "UNKNOWN"
    if yaw is not None and pitch is not None and all(isfinite(a) for a in (yaw, pitch)):
        head = "SIDE" if abs(yaw) >= 25 else "DOWN" if pitch >= 15 else "FRONT" if abs(yaw) <= 15 else "UNKNOWN"

    gaze = "UNKNOWN"
    # MediaPipe refined right/left iris centers are landmarks 468/473.
    if len(pts) >= 478 and all(visibility[s] == "CLEAR" for s in ("left_eye", "right_eye")):
        gaze = estimate_eye_gaze(((left_points, pts[473]), (right_points, pts[468])), head)
    face = _patch(rgb, box)
    result = {"region_boxes": boxes, "visibility_measured": visibility, "visibility": dict(visibility),
              "region_signatures": signatures, "head_direction": head, "eye_gaze": gaze,
              "yaw": yaw, "facial_measurement_version": 3}
    if face is not None:
        result["face_signature"] = _signature(face, (6, 6))
        result["luma"] = round(float(np.asarray(Image.fromarray(face).convert("L")).mean()) / 255, 4)
    eye_box = measure_upright_roi(left_points + right_points, image_size=size)
    crop = _patch(rgb, eye_box, pad=.15)
    if crop is not None:
        image = Image.fromarray(crop)
        image.thumbnail((156, 64), Image.Resampling.LANCZOS)
        stream = BytesIO()
        image.save(stream, "JPEG", quality=80)
        result["eye_crop_jpeg"] = base64.b64encode(stream.getvalue()).decode("ascii")
    return result
