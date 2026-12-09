"""Read packaged smoke outputs and verify SQLite provenance and copied file bytes."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from package_windows import MODEL_HASH, digest

FIXTURE_REFERENCE = Path(__file__).resolve().parent / "reference" / "cc0_raw_reference.json"


def verify(app_data: Path, export: Path, *, cancelled: bool):
    reference = json.loads(FIXTURE_REFERENCE.read_text(encoding="utf-8"))
    expected = {row["camera_file"]: row["source_sha256"] for row in reference["records"]}
    if not app_data.is_file():
        raise RuntimeError("Packaged session catalog missing")
    catalog = app_data.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(catalog, uri=True)) as db:
        runs = db.execute("SELECT source_mode,total FROM session_catalog").fetchall()
        records = [
            json.loads(line) for (line,) in db.execute("SELECT payload_json FROM run_photo_snapshots")
        ]
    exports = list(path for path in export.rglob("*") if path.is_file())
    if cancelled:
        if runs or records or exports:
            raise RuntimeError("The cancelled session committed a run or an export")
        return {"completed_runs": 0, "exported_files": 0}

    if runs != [("RAW_ONLY", 6)] or len(records) != len(expected):
        raise RuntimeError("Expected one completed RAW-only run with all six fixtures")
    decoded = {}
    kept = {}
    overrides = []
    worker_pids = set()
    for entry in records:
        name = entry["primary"]["relative"]
        if name not in expected or name in decoded or entry["status"] != "OK":
            raise RuntimeError(f"Unexpected decoded RAW snapshot: {name}")
        decision = entry["decision"]
        evidence = entry["face_evidence"]
        if (
            evidence.get("model_sha256") != MODEL_HASH
            or evidence.get("model_provider") != "CPU"
            or evidence.get("review_only") is not True
            or not isinstance(evidence.get("worker_pid"), int)
        ):
            raise RuntimeError(f"Bundled review-only model evidence missing: {name}")
        worker_pids.add(evidence["worker_pid"])
        decoded[name] = expected[name]
        if decision["override"] is not None:
            overrides.append({"name": name, "kept": decision["override"], "revision": decision["revision"]})
        effective = decision["auto_keep"] if decision["override"] is None else decision["override"]
        if effective:
            kept[name] = expected[name]
    if len(overrides) != 1 or not kept or overrides[0]["revision"] <= 0:
        raise RuntimeError("Expected exactly one durable manual decision and a nonempty verified selection")
    output = {path.name: digest(path) for path in exports}
    if len(output) != len(exports) or output != kept:
        raise RuntimeError("COPY destination file set or SHA-256 differs from reviewed decisions")
    return {
        "completed_runs": 1,
        "decoded_fixture_sha256": decoded,
        "model_sha256": MODEL_HASH,
        "model_provider": "CPU",
        "review_only": True,
        "worker_pids": sorted(worker_pids),
        "manual_decision": overrides[0],
        "copied_fixture_sha256": output,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--export", type=Path, required=True)
    parser.add_argument("--cancelled", action="store_true")
    args = parser.parse_args()
    print(json.dumps(verify(args.catalog.resolve(), args.export.resolve(), cancelled=args.cancelled)))


if __name__ == "__main__":
    main()
