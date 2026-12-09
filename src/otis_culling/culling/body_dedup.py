"""Conservative, pair-local selection from two overlapping body detections."""
from __future__ import annotations

from math import dist, isfinite

from ..models.subject_context import _head_matches
from .moments import _in_frame_box

_UPPER_JOINTS = {"0", "11", "12", "13", "14", "15", "16"}


def _point(value, *, normalized=False):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(type(v) in (int, float) and isfinite(v) for v in value)
            and (not normalized or all(0 <= v <= 1 for v in value)))


def _area(box):
    return box[2] * box[3]


def _intersection(first, second):
    x, y, w, h = first
    a, b, width, height = second
    return (max(0., min(x + w, a + width) - max(x, a))
            * max(0., min(y + h, b + height) - max(y, b)))


def _pose(body):
    joints = body.get("pose")
    if not isinstance(joints, dict) or not all(_point(point) for point in joints.values()):
        return None
    return joints


def _hands(body):
    sides = body.get("hands", {})
    if not isinstance(sides, dict) or not sides.keys() <= {"left", "right"}:
        return None
    for hand in sides.values():
        if (not isinstance(hand, dict) or _in_frame_box(hand.get("region")) is None
                or not isinstance(hand.get("shape"), (list, tuple)) or not hand["shape"]
                or not all(_point(point) for point in hand["shape"])):
            return None
    return sides


def _hands_agree(left, right):
    for side in left.keys() & right.keys():
        first, second = left[side], right[side]
        first_box, second_box = first["region"], second["region"]
        if (_intersection(first_box, second_box) < .85 * min(_area(first_box), _area(second_box))
                or len(first["shape"]) != len(second["shape"])
                or any(dist(a, b) > .15 for a, b in zip(first["shape"], second["shape"]))):
            return False
    return True


def _cropped_foot_edges(body):
    """Only below-frame ankle/heel/toe points of the already linked subject."""
    edges = body.get("edge_landmarks", ())
    if not isinstance(edges, (tuple, list)):
        return None
    for edge in edges:
        if not isinstance(edge, dict) or edge.get("index") not in {27, 28, 29, 30, 31, 32}:
            return None
        point = edge.get("point")
        if not _point(point) or not (0 <= point[0] <= 1 and 1 < point[1] <= 1.15):
            return None
    return edges


def representative_body(record, bodies):
    """Return an existing detection only when the other adds no distinct evidence."""
    if len(bodies) != 2 or not all(isinstance(body, dict) for body in bodies):
        return None
    first, second = bodies
    face_index = first.get("face_index")
    faces = record.face_evidence.get("face_observations", ())
    if (not isinstance(faces, (list, tuple))
            or type(face_index) is not int or type(second.get("face_index")) is not int
            or face_index != second["face_index"] or not 0 <= face_index < len(faces)):
        return None
    face = faces[face_index]
    located = [item for item in faces if isinstance(item, dict) and _in_frame_box(item.get("face_region"))]
    if (not isinstance(face, dict) or face.get("validity") != "VALID"
            or face.get("match_confidence") != "HIGH" or not face.get("scene_person_id")):
        return None

    boxes = [_in_frame_box(body.get("region")) for body in bodies]
    centers = [body.get("center") for body in bodies]
    heads = [body.get("head") for body in bodies]
    shoulders = [body.get("shoulder_px") for body in bodies]
    if (any(box is None for box in boxes) or not all(_point(p, normalized=True) for p in centers + heads)
            or not all(type(w) in (int, float) and isfinite(w) and w > 0 for w in shoulders)
            or dist(*centers) > .02 or dist(*heads) > .02 or max(shoulders) / min(shoulders) > 1.15
            or any(_head_matches(body, located) != [face] for body in bodies)):
        return None
    overlap = _intersection(*boxes)
    areas = [_area(box) for box in boxes]
    if overlap < .85 * min(areas):
        return None

    orientations = [body.get("orientation") or "UNKNOWN" for body in bodies]
    if orientations[0] != orientations[1] and "UNKNOWN" not in orientations:
        return None
    observation = record.quality_evidence["variant_observation"]
    # Keep independent edge/partial-subject evidence in the normal path.
    # An already linked body's feet outside the bottom crop do not indicate
    # another person, but their evidence must remain in the retained detection.
    edges = [_cropped_foot_edges(body) for body in bodies]
    if (any(items is None for items in edges)
            or (observation.get("body_edge_mask") or {}).get("matches")
            or (any(edges) and record.quality_evidence.get("edge_regions"))):
        return None

    poses = [_pose(body) for body in bodies]
    hands = [_hands(body) for body in bodies]
    if any(value is None for value in poses + hands) or not _hands_agree(*hands):
        return None
    common = poses[0].keys() & poses[1].keys()
    # Both shoulders and the head must agree, with at least one observed
    # elbow/wrist chain. Missing landmarks on the other arm add no evidence.
    if (not {"0", "11", "12"} <= common
            or not ({"13", "15"} <= common or {"14", "16"} <= common)
            or any(dist(poses[0][key], poses[1][key]) > (.15 if key in _UPPER_JOINTS else .30 if key in {"23", "24"} else .26)
                   for key in common)):
        return None

    roles = (record.quality_evidence.get("subject_policy") or {}).get("roles", {})
    candidates = []
    for kept, other in ((0, 1), (1, 0)):
        if (all(edge in edges[kept] for edge in edges[other])
                and poses[other].keys() <= poses[kept].keys() and hands[other].keys() <= hands[kept].keys()
                and overlap >= .85 * areas[other]
                and (orientations[other] == "UNKNOWN" or orientations[other] == orientations[kept])
                and roles.get(f"body-{other}") in (None, roles.get(f"body-{kept}"))):
            candidates.append(kept)
    if not candidates:
        return None
    index = max(candidates, key=lambda i: (len(poses[i]), len(hands[i]), areas[i]))
    return bodies[index]
