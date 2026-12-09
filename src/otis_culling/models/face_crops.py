"""Square face crops for running the landmark model on small faces."""
from __future__ import annotations

from math import dist

import cv2
import numpy as np

CROP_SCALE = 2.2
CROP_SIZE = 256
MIN_FACE_PX = 24
LOCATOR_SCORE = 0.75


def square_crop(box, width, height, scale=CROP_SCALE):
    cx = (box[0] + box[2] / 2) * width
    cy = (box[1] + box[3] / 2) * height
    side = max(1, round(scale * max(box[2] * width, box[3] * height)))
    return round(cx - side / 2), round(cy - side / 2), side


def extract_square(rgb, left, top, side, size=CROP_SIZE):
    height, width = rgb.shape[:2]
    canvas = np.zeros((side, side, 3), np.uint8)
    x0, y0 = max(0, left), max(0, top)
    x1, y1 = min(width, left + side), min(height, top + side)
    if x1 > x0 and y1 > y0:
        canvas[y0 - top:y1 - top, x0 - left:x1 - left] = rgb[y0:y1, x0:x1]
    interpolation = cv2.INTER_AREA if side > size else cv2.INTER_LINEAR
    return np.ascontiguousarray(cv2.resize(canvas, (size, size), interpolation=interpolation))


def to_frame(points_unit, left, top, side):
    return [(left + x * side, top + y * side) for x, y in points_unit]


def pick_center(sets):
    best, best_distance = None, None
    for index, points in enumerate(sets):
        if not points:
            continue
        center = (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
        distance = dist(center, (.5, .5))
        if distance <= .25 and (best is None or distance < best_distance):
            best, best_distance = index, distance
    return best
