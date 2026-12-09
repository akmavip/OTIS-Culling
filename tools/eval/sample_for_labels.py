"""Pick about 150 photos per folder for hand labelling.

Usage: python tools/eval/sample_for_labels.py <result.json> <labels.csv>
"""
import csv
import json
import random
import sys
from pathlib import Path

FIELDS = ["folder", "file", "verdict", "reason", "group", "best"]
BURST_GAP_S = 2.0
BURST_TARGET = 60
STRATA = (("KEEP", 50), ("REVIEW", 20), ("REJECT", 20))


def pick_sample(rows: list[dict], *, seed: int = 7) -> list[str]:
    ordered = sorted(rows, key=lambda r: r["captured_at"])
    bursts, current = [], []
    for row in ordered:
        if current and row["captured_at"] - current[-1]["captured_at"] <= BURST_GAP_S:
            current.append(row)
        else:
            if len(current) >= 2:
                bursts.append(current)
            current = [row]
    if len(current) >= 2:
        bursts.append(current)
    chosen: list[dict] = []
    for burst in bursts:
        if len(chosen) >= BURST_TARGET:
            break
        chosen.extend(burst)
    taken = {r["file"] for r in chosen}
    rng = random.Random(seed)
    for outcome, count in STRATA:
        pool = [r for r in ordered if r["outcome"] == outcome and r["file"] not in taken]
        pick = pool if len(pool) <= count else rng.sample(pool, count)
        chosen.extend(pick)
        taken.update(r["file"] for r in pick)
    chosen.sort(key=lambda r: r["captured_at"])
    return [r["file"] for r in chosen]


def main(argv=None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        raise SystemExit("usage: sample_for_labels.py <result.json> <labels.csv>")
    data = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    target = Path(args[1])
    existing = []
    if target.exists():
        with target.open(newline="", encoding="utf-8-sig") as stream:
            existing = list(csv.DictReader(stream))
    for name in pick_sample(data["rows"]):
        existing.append(dict(folder=data["folder"], file=name, verdict="", reason="", group="", best=""))
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(existing)
    print(f"{len(existing)} rows in {target}")


if __name__ == "__main__":
    main()
