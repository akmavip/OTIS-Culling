"""Score a folder run against the hand-labelled answer set.

Usage: python tools/eval/score.py <result.json> <labels.csv> [<baseline.json>]
"""
import csv
import json
import sys
from pathlib import Path

TARGETS = (
    ("keep_correct", "Ảnh trong Đạt đúng là không lỗi, không trùng", "≥ 0,95", lambda v: v >= .95),
    ("dup_caught", "Ảnh trùng/cùng khoảnh khắc bị bắt", "≥ 0,90", lambda v: v >= .90),
    ("closed_leak", "Mắt nhắm của chủ thể lọt vào Đạt", "≤ 0,05", lambda v: v <= .05),
    ("rep_agree", "Tấm đại diện app chọn trùng với người dùng", "≥ 0,90", lambda v: v >= .90),
    ("review_rate", "Tỉ lệ ảnh vào Duyệt", "≤ 0,10", lambda v: v <= .10),
    ("time_ratio", "Thời gian phân tích so với bản gốc", "≤ 1,30", lambda v: v <= 1.30),
)


def _ratio(numerator: int, denominator: int):
    return numerator / denominator if denominator else None


def score(rows: list[dict], labels: list[dict], *, seconds: float,
          baseline_seconds: float | None) -> dict:
    outcome = {r["file"]: r["outcome"] for r in rows}
    labelled = [l for l in labels if l["file"] in outcome]

    def is_best_or_alone(label):
        return not label.get("group") or label.get("best") == "1"

    kept = [l for l in labelled if outcome[l["file"]] == "KEEP"]
    keep_correct = _ratio(sum(1 for l in kept if l["verdict"] == "KEEP" and is_best_or_alone(l)), len(kept))

    groups: dict[str, list[dict]] = {}
    for label in labelled:
        if label.get("group"):
            groups.setdefault(label["group"], []).append(label)
    groups = {g: m for g, m in groups.items() if len(m) >= 2}
    spares = [l for m in groups.values() for l in m if l.get("best") != "1"]
    dup_caught = _ratio(sum(1 for l in spares if outcome[l["file"]] != "KEEP"), len(spares))

    closed = [l for l in labelled if l["verdict"] == "REJECT" and l.get("reason") == "EYES_CLOSED"]
    closed_leak = _ratio(sum(1 for l in closed if outcome[l["file"]] == "KEEP"), len(closed))

    eligible = agree = 0
    for members in groups.values():
        best = [l for l in members if l.get("best") == "1"]
        app_kept = [l for l in members if outcome[l["file"]] == "KEEP"]
        if best and app_kept:
            eligible += 1
            agree += int(len(app_kept) == 1 and app_kept[0]["file"] == best[0]["file"])
    rep_agree = _ratio(agree, eligible)

    review_rate = _ratio(sum(1 for r in rows if r["outcome"] == "REVIEW"), len(rows))
    time_ratio = seconds / baseline_seconds if baseline_seconds else None
    return dict(keep_correct=keep_correct, dup_caught=dup_caught, closed_leak=closed_leak,
                rep_agree=rep_agree, review_rate=review_rate, time_ratio=time_ratio)


def render(result: dict) -> str:
    lines = ["| Chỉ tiêu | Giá trị | Mục tiêu | Kết quả |", "| --- | --- | --- | --- |"]
    for key, name, target, passes in TARGETS:
        value = result[key]
        if value is None:
            lines.append(f"| {name} | — | {target} | — |")
        else:
            lines.append(f"| {name} | {value:.3f} | {target} | {'ĐẠT' if passes(value) else 'CHƯA ĐẠT'} |")
    return "\n".join(lines)


def main(argv=None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) not in (2, 3):
        raise SystemExit("usage: score.py <result.json> <labels.csv> [<baseline.json>]")
    data = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    with Path(args[1]).open(newline="", encoding="utf-8-sig") as stream:
        labels = [l for l in csv.DictReader(stream)
                  if l["folder"] == data["folder"] and l["verdict"] in ("KEEP", "REJECT")]
    baseline = None
    if len(args) == 3:
        baseline = json.loads(Path(args[2]).read_text(encoding="utf-8"))["seconds"]
    print(render(score(data["rows"], labels, seconds=data["seconds"], baseline_seconds=baseline)))


if __name__ == "__main__":
    main()
