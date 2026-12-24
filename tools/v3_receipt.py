"""Read local OTIS traces. Print aggregate measurements only, never client paths."""
import argparse
from collections import Counter
import json
from pathlib import Path


def receipt(path):
    start = saved = shown = None
    calls = Counter()
    time_ms = Counter()
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            event = row.get("event")
            if event == "ANALYSIS_START":
                start, saved, shown = row, None, None
                calls.clear()
                time_ms.clear()
                continue
            if not start or not start.get("trace_id") or row.get("trace_id") != start["trace_id"]:
                continue
            if event == "DONE_SAVED" and row.get("generation") == start.get("generation"):
                saved = row
            if saved and event == "DONE_SHOWN" and row.get("generation") == start.get("generation"):
                shown = row
            if event and isinstance(row.get("elapsed_ms"), (int, float)):
                calls[event] += 1
                time_ms[event] += row["elapsed_ms"]
    if not shown or not shown.get("since_click_ms"):
        return None
    seconds = shown["since_click_ms"] / 1000
    n = shown["successful"]
    return dict(trace=start["trace_id"], mode=start.get("source_mode"),
                force_cold=start.get("force_cold"), fresh=start.get("fresh"),
                resume=start.get("resume_cached"), policy=start.get("policy_sha256"),
                successful=n, incomplete=shown["photos"]-n, seconds=seconds,
                images_per_second=n/seconds, calls=calls, cumulative_worker_ms=time_ms)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    for file in parser.parse_args().files:
        print(json.dumps(receipt(file) or {"incomplete_trace": True}, sort_keys=True))
