"""Check a complete v3 stream on a local QA album using the production providers."""
import argparse
from collections import Counter
from hashlib import file_digest
import json
from multiprocessing import freeze_support
from pathlib import Path
from time import monotonic


def inventory(root):
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            with path.open("rb") as stream:
                result[path.relative_to(root).as_posix()] = file_digest(stream, "sha256").hexdigest()
    return result


def run(album, output, overrides=None):
    from otis_culling.core import CullingSettings, needs_review, record_outcome
    from otis_culling.face import default_model_paths
    from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
    from otis_culling.models.variant_landmarks import close_variant_worker
    from otis_culling.workflows.stream_analysis import analyze_stream, source_roots

    if output.resolve().is_relative_to(album):
        raise ValueError("Place the QA report outside the source album")
    before = inventory(album)
    saved = json.loads(overrides.read_text(encoding="utf-8")) if overrides else {}
    if not all(k in before and isinstance(v, bool) for k, v in saved.items()):
        raise ValueError("Manual decisions do not match the input album")
    settings = CullingSettings(workflow_version=3)
    roots = source_roots(album, None, settings.source_mode)
    face, blink = default_model_paths()
    if face is None or blink is None:
        raise RuntimeError("Missing verified face or BlinkCNN weights for this QA run")
    analyzer = IsolatedFaceAnalyzer(face, blink, settings)
    started = monotonic()
    timings = {}
    def photo(record, pos, size):
        timings.setdefault("first", round(monotonic() - started, 2))
        if pos == 1 or not pos % 10:
            print("analyzed", pos, flush=True)
    try:
        records = analyze_stream(roots, settings, face_analyzer=analyzer, on_photo=photo)
    finally:
        analyzer.close()
        close_variant_worker()
    timings["complete"] = round(monotonic() - started, 2)
    def disposition(record):
        verdict = record_outcome(record)
        if verdict is not None:
            return "KEEP" if verdict else "REJECT"
        return "REVIEW" if needs_review(record) else "UNSCORED"

    raw_outcomes = Counter(disposition(record) for record in records)
    if saved:
        from otis_culling.culling.scenes import resolve_manual_choices
        for r in records:
            if r.asset.relative_path in saved:
                r.decision.set_manual(saved[r.asset.relative_path])
        resolve_manual_choices(records)
    outcomes, coverage, diag, issues = Counter(), Counter(), Counter(), Counter()
    rows = []
    for r in records:
        bucket = disposition(r)
        outcomes[bucket] += 1
        q = r.quality_evidence
        face = r.face_evidence
        measured = q.get("variant_observation", {})
        coverage["variant_measured"] += int(measured.get("status") == "MEASURED")
        coverage["variant_model_available"] += int(bool(measured) and not measured.get("diagnostic"))
        coverage["face_model_returned"] += int(face.get("model_sha256") is not None)
        coverage["face_observations"] += len(face.get("face_observations", []))
        coverage["faces_with_two_blink_scores"] += sum(all(f.get(k) is not None for k in ("left_blink_score","right_blink_score")) for f in face.get("face_observations", []))
        for code in r.diagnostics:
            diag[code.split(":", 1)[0]] += 1
        issues.update(r.decision.issues)
        rows.append(dict(file=r.asset.relative_path, outcome=bucket, eyes=r.eye_status, issues=sorted(r.decision.issues),
                         scene_state=q.get("burst_v3", {}).get("state"), representative=q.get("burst_v3", {}).get("representative_name")))
    after = inventory(album)
    report = dict(total=len(records), raw_outcomes=dict(raw_outcomes), outcomes=dict(outcomes), coverage=dict(coverage),
                  diagnostics=dict(diag), issues=dict(issues), seconds=timings, unchanged_sources=before == after,
                  matched_originals=sum(before.get(r.asset.relative_path)==r.source_fingerprints.get(str(r.asset.path),{}).get("sha256") for r in records),
                  manual_overrides=len(saved), rows=rows)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k!="rows"}), flush=True)
    assert records and before == after and report["matched_originals"] == len(records)
    assert coverage["face_model_returned"] == len(records) and coverage["variant_model_available"] == len(records)
    assert coverage["faces_with_two_blink_scores"] > 0


if __name__ == "__main__":
    freeze_support()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("album", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--overrides", type=Path)
    args = parser.parse_args()
    run(args.album.resolve(), args.output, args.overrides)
