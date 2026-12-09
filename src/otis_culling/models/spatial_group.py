"""Classify spacing between distinct people within one upright frame."""
from itertools import combinations
from math import hypot, isfinite
from statistics import median


def _valid_box(box):
    return (isinstance(box, (list, tuple)) and len(box) == 4
            and all(type(v) in (float, int) and isfinite(v) for v in box)
            and min(box) >= 0 and min(box[2:]) > 0
            and box[0] + box[2] <= 1.00002 and box[1] + box[3] <= 1.00002)


def _overlap(a, b):
    w = max(0, min(a[0]+a[2], b[0]+b[2]) - max(a[0], b[0]))
    h = max(0, min(a[1]+a[3], b[1]+b[3]) - max(a[1], b[1]))
    return w*h/min(a[2]*a[3], b[2]*b[3])


def _gap(a, b, size):
    dx = max(0, a[0]-b[0]-b[2], b[0]-a[0]-a[2])
    dy = max(0, a[1]-b[1]-b[3], b[1]-a[1]-a[3])
    return hypot(dx*size[0], dy*size[1])


def spatial_group(record, settings):
    obs = record.quality_evidence.get("variant_observation", {})
    params = (getattr(settings, "decision_policy", None) or {}).get("params", {})
    minimum = max(2, params.get("cluster_min", 2))
    threshold = params.get("cluster_gap", 2.5)
    result = dict(status="CLEAR", threshold=threshold, minimum=minimum, members=[], outsiders=[],
                  distances={}, boxes={}, unit="", reason="Không đủ người trong khung.")
    def uncertain(reason):
        result.update(status="UNCERTAIN", reason=reason)
        return result

    faces = record.face_evidence.get("face_observations", [])
    bodies = obs.get("people", [])
    links = {}
    for i, body in enumerate(bodies):
        index = body.get("face_index")
        if index is not None:
            if type(index) != int or not 0 <= index < len(faces) or index in links:
                return uncertain("Liên kết mặt và thân không duy nhất.")
            links[index] = i
    if len(faces) + len(bodies) - len(links) < minimum + 1:
        return result
    if obs.get("status") == "UNKNOWN":
        return uncertain("Phép đo vị trí người chưa hoàn chỉnh.")
    roles = record.quality_evidence.get("subject_policy", {}).get("roles", {})
    # Use a consistent anatomical region across the frame; mixing face and torso
    # boxes makes both proximity and the scale of the distance unreliable.
    if bodies and len(faces) != len(links):
        return uncertain("Chưa ghép đủ vị trí mặt và thân trong khung.")
    if bodies:
        ids = {i: faces[j]["face_id"] for j, i in links.items()}
        entries = [(ids.get(i, f"body-{i}"), b.get("region")) for i, b in enumerate(bodies)]
    else:
        entries = [(f["face_id"], f.get("face_region")) for f in faces]
        if any(f.get("validity") != "VALID" for f in faces):
            return uncertain("Vị trí mặt chưa được xác nhận.")
    boxes = dict(entries)
    if len(boxes) != len(entries) or not all(_valid_box(v) for v in boxes.values()):
        return uncertain("Thiếu vị trí hoặc trùng mã người.")
    if any(_overlap(a,b) >= .8 for a,b in combinations(boxes.values(), 2)):
        return uncertain("Vùng người chồng nhau, chưa loại trừ đếm trùng.")
    size = obs.get("size") or [record.asset.width, record.asset.height]
    if len(size) != 2 or not all(type(v) in (float,int) and isfinite(v) and v > 0 for v in size):
        return uncertain("Thiếu kích thước khung hình để chuẩn hóa khoảng cách.")
    result["boxes"] = boxes
    widths = {key: box[2]*size[0] for key,box in entries}
    unit = "bề ngang thân" if bodies else "bề ngang mặt"
    if bodies and obs.get("size") and all(type(b.get("shoulder_px")) in (int,float)
                                           and isfinite(b["shoulder_px"]) and b["shoulder_px"] > 0 for b in bodies):
        widths = {key:b["shoulder_px"] for (key,_), b in zip(entries, bodies)}
        unit = "bề ngang vai"
    result["unit"] = unit
    # Adjacent members are within one typical width of one another.
    groups = []
    remaining = {key for key in boxes if roles.get(key) != "BACKGROUND"}
    while remaining:
        group = {min(remaining)}
        frontier = list(group)
        remaining -= group
        while frontier:
            key = frontier.pop()
            nearby = {j for j in remaining if _gap(boxes[key], boxes[j], size) <= median((widths[key], widths[j]))}
            group.update(nearby)
            frontier.extend(nearby)
            remaining -= nearby
        if len(group) >= minimum:
            groups.append(group)
    if not groups:
        return uncertain("Không xác lập được cụm chính.")
    protected = {key for key in boxes if roles.get(key) in {"SUBJECT","PINNED"}}
    def rank(group):
        return len(group & protected), len(group)
    groups.sort(key=rank, reverse=True)
    if len(groups) > 1 and rank(groups[0]) == rank(groups[1]):
        return uncertain("Hai cụm có khả năng ngang nhau.")
    main = groups[0]
    scale = median(widths[key] for key in main)
    result["members"] = sorted(main)
    result["reason"] = "Không có người tách đủ xa."
    for key in sorted(boxes.keys() - main - protected):
        gap = min(_gap(boxes[key], boxes[j], size) for j in main)/scale
        result["distances"][key] = gap
        if gap > threshold + 1e-9:
            result["outsiders"].append(key)
    if result["outsiders"]:
        result.update(status="CONFIRMED", reason="Có người tách khỏi cụm chính.")
    return result
