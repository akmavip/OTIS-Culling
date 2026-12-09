"""Pose-associated semantic evidence of contact with a lateral image border."""
from __future__ import annotations

from collections import Counter
from math import ceil

import cv2
import numpy as np

from .edge_evidence import BODY_WARN_AREA, EPS, POSE_BORDER_TOL, _area, _box, _intersection, _number, _pose_cut
from .face_parsing import MIN_BIOLOGICAL_FRACTION, MODEL_SHA256

VERSION = 1
SIZE = 256
# The parser spike discards components smaller than 16 classified pixels.
_MIN_COMPONENT_PIXELS = 16


def _side(box):
    left, _, width, _ = box
    if left <= POSE_BORDER_TOL + EPS and left + width >= 1 - POSE_BORDER_TOL - EPS:
        return None
    if left <= POSE_BORDER_TOL + EPS:
        return "LEFT"
    if left + width >= 1 - POSE_BORDER_TOL - EPS:
        return "RIGHT"
    return None


def _body_rows(box):
    top, height = box[1], box[3]
    return int(top * SIZE), min(SIZE, ceil((top + height) * SIZE))


def _seed(person, box):
    center = person.get("center")
    if not (box and isinstance(center, (list, tuple)) and len(center) == 2 and all(_number(v) for v in center)):
        return None
    x, y = center
    left, top, width, height = box
    if not (left <= x < left + width and top <= y < top + height):
        return None
    return [int(x * SIZE), int(y * SIZE)]


def needs_body_edge_mask(observation):
    """Allow at most one pass for a measured lateral candidate without a pose cut."""
    if observation.get("status") != "MEASURED":
        return False
    for person in observation["people"]:
        box = _box(person.get("region"))
        if (box and _side(box) and _seed(person, box)
                and _area(box) >= BODY_WARN_AREA and not _pose_cut(person, box)):
            return True
    return False


def match_body_edge_components(labels, people):
    """Use a connected skin/clothes component containing exactly one pose center."""
    if labels.shape != (SIZE, SIZE):
        raise ValueError("Unexpected body edge mask dimensions")
    pixels = np.isin(labels, (2, 4)).astype(np.uint8)
    _, components, stats, _ = cv2.connectedComponentsWithStats(pixels, connectivity=8)
    boxes = [_box(person.get("region")) for person in people]
    seeds = [_seed(person, box) for person, box in zip(people, boxes)]
    ids = [int(components[seed[1], seed[0]]) if seed is not None else 0 for seed in seeds]
    owners = Counter(ids)
    matches = []
    for index, (box, seed, component) in enumerate(zip(boxes, seeds, ids)):
        if not component or owners[component] != 1 or not box:
            continue
        side = _side(box)
        x, y, width, height, area = map(int, stats[component])
        if side is None or area < _MIN_COMPONENT_PIXELS:
            continue
        column = 0 if side == "LEFT" else SIZE - 1
        top, bottom = _body_rows(box)
        border_rows = np.flatnonzero(components[top:bottom, column] == component) + top
        if not border_rows.size:
            continue
        mask = components == component
        skin = int(np.count_nonzero(labels[mask] == 2))
        if MIN_BIOLOGICAL_FRACTION <= skin / area < 1:
            matches.append(dict(body_index=index, seed_px=seed, bbox_px=[x, y, width, height],
                                skin_pixels=skin, clothes_pixels=area - skin, side=side,
                                border_pixels=int(border_rows.size),
                                border_range_px=[int(border_rows[0]), int(border_rows[-1]) + 1]))
    return dict(version=VERSION, model_sha256=MODEL_SHA256, matches=matches)


def body_mask_intrusion(observation, bodies, index, box, anchors):
    """Verify stored raw pixel evidence against current pose and selected subjects."""
    mask = observation.get("body_edge_mask")
    if not (isinstance(mask, dict) and type(mask.get("version")) is int and mask["version"] == VERSION
            and mask.get("model_sha256") == MODEL_SHA256 and isinstance(mask.get("matches"), list)):
        return None
    matches = [row for row in mask["matches"]
               if isinstance(row, dict) and type(row.get("body_index")) is int and row["body_index"] == index]
    if len(matches) != 1:
        return None
    match = matches[0]
    seed, side = _seed(bodies[index], box), _side(box)
    bounds = match.get("bbox_px")
    if (seed is None or match.get("seed_px") != seed or side is None or match.get("side") != side
            or not isinstance(bounds, list) or len(bounds) != 4
            or any(type(value) is not int for value in bounds)):
        return None
    x, y, width, height = bounds
    if not (0 <= x <= seed[0] < x + width <= SIZE and 0 <= y <= seed[1] < y + height <= SIZE):
        return None
    if (side == "LEFT" and x != 0) or (side == "RIGHT" and x + width != SIZE):
        return None
    skin, clothes, border = (match.get(k) for k in ("skin_pixels", "clothes_pixels", "border_pixels"))
    if (any(type(n) is not int or n <= 0 for n in (skin, clothes, border))
            or not max(border, _MIN_COMPONENT_PIXELS) <= skin + clothes <= width * height
            or skin / (skin + clothes) < MIN_BIOLOGICAL_FRACTION):
        return None
    border_range = match.get("border_range_px")
    if (not isinstance(border_range, list) or len(border_range) != 2
            or any(type(value) is not int for value in border_range)):
        return None
    start, stop = border_range
    top, bottom = _body_rows(box)
    if not (max(y, top) <= start < stop <= min(y + height, bottom) and border <= stop - start):
        return None
    component_box = [value / SIZE for value in bounds]
    if any(_intersection(component_box, anchor) > 0 for _, anchor in anchors):
        return None
    for other_index, person in enumerate(bodies):
        if other_index == index:
            continue
        other_seed = _seed(person, _box(person.get("region")))
        if other_seed is not None and x <= other_seed[0] < x + width and y <= other_seed[1] < y + height:
            return None
    return dict(kind="POSE_ASSOCIATED_EDGE_MASK", side=side, box=component_box, seed_px=seed,
                skin_pixels=skin, clothes_pixels=clothes, border_pixels=border,
                border_range_px=border_range, model_sha256=MODEL_SHA256, version=VERSION)
