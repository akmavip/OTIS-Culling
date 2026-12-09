"""Probe the allowed G4.1 subset once and compare presets without more inference."""
from __future__ import annotations

import argparse
from copy import deepcopy
import csv
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools import qa_v5 as qa
from tools.eval.run_folder import folder_members, json_value


def summarize_pairs(records, expectations):
    from otis_culling.core import disposition

    indexed = {row.asset.relative_path: row for row in records}
    if len(indexed) != len(records):
        raise ValueError("duplicate relative asset path")
    pairs = []
    for (first, second), expected in expectations.items():
        if first not in indexed or second not in indexed or first == second:
            raise ValueError("pair outside the chosen subset")
        a, b = indexed[first], indexed[second]
        burst_a, burst_b = (row.quality_evidence.get("burst_v3", {}) for row in (a, b))
        same_group = bool(burst_a.get("set_id") and burst_a["set_id"] == burst_b.get("set_id"))
        outcomes = [disposition(row) for row in (a, b)]
        keeper_count = outcomes.count("keep")
        pair = burst_a.get("pair_evidence", {}).get(b.asset.asset_id)
        pairs.append(dict(first=first, second=second, expected=expected, same_set=same_group,
                          eligible_keepers=keeper_count, outcomes=outcomes, evidence=pair,
                          representatives=[burst_a.get("representative_id"), burst_b.get("representative_id")]))
    return dict(pairs=pairs, same_pairs_with_one_keeper=sum(
        row["expected"] == "SAME" and row["same_set"] and row["eligible_keepers"] == 1 for row in pairs),
        distinct_pairs_collapsed=sum(row["expected"] == "DIFFERENT" and row["same_set"] for row in pairs),
        evaluated_pairs=len(pairs))


def _expectations(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        result = {}
        for line in rows:
            key = tuple(sorted((line["file_a"], line["file_b"])))
            if line["expected"] not in {"SAME", "DIFFERENT"} or key in result or key[0] == key[1]:
                raise ValueError(f"invalid pair label: {key}")
            result[key] = line["expected"]
        return result


def bind_label_paths(expectations, members):
    by_name = {}
    for relative in members:
        by_name.setdefault(Path(relative).name, []).append(relative)
    bound = {}
    for (first, second), expected in expectations.items():
        candidates = [by_name.get(name, []) if name not in members else [name] for name in (first, second)]
        if any(len(paths) != 1 for paths in candidates):
            raise ValueError(f"missing or ambiguous pair label: {first}, {second}")
        key = tuple(sorted((candidates[0][0], candidates[1][0])))
        if key[0] == key[1] or key in bound:
            raise ValueError(f"duplicate resolved pair label: {key}")
        bound[key] = expected
    return bound


def _settings(style="balanced", version=0):
    from otis_culling.core import CullingSettings
    from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
    policy = factory_snapshot("standard", variant_policy_version=version)
    policy["params"]["moment_style"] = style
    return snapshot_settings(CullingSettings(workflow_version=3), policy)


def _measure(folder, settings, run):
    from otis_culling.engine import analyze_folder
    from otis_culling.face import default_model_paths
    from otis_culling.models.health import blocking_problems, check_model_health, runtime_problems
    from otis_culling.models.isolated_face import IsolatedFaceAnalyzer
    from otis_culling.models.variant_landmarks import close_variant_worker

    health = check_model_health(settings)
    qa.atomic_json(run / "model_health.json", health)
    if problems := blocking_problems(health):
        raise ValueError(f"required model health blocked: {problems}")
    face = IsolatedFaceAnalyzer(*default_model_paths(), settings)
    try:
        rows = analyze_folder(folder, settings, face_analyzer=face,
                              on_progress=lambda n,total: print(f"{n}/{total}", flush=True))
        if problems := runtime_problems(rows, health):
            raise ValueError(f"runtime model health blocked: {problems}")
        return rows
    finally:
        face.close()
        close_variant_worker()


def _compare_presets(records, expectations):
    from otis_culling.culling.groups import DuplicateService
    from otis_culling.models.embeddings import CandidateVerifier, EmbeddingAdapter

    result = {"reference_v0": summarize_pairs(records, expectations)}
    for style in ("strict", "balanced", "compact"):
        started = time.perf_counter()
        working = deepcopy(records)
        # A missing vector can limit coverage. It must not trigger another
        # production inference pass or silently become evidence of a match.
        verifier = CandidateVerifier.configured(cached_only=True)
        with patch.object(EmbeddingAdapter, "embed", side_effect=AssertionError("replay attempted inference")):
            DuplicateService(verifier).apply_groups(working, _settings(style, 1))
        result[style] = dict(summarize_pairs(working, expectations), replay_inference_calls=0,
                             comparison_seconds=time.perf_counter()-started)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path, required=True)
    args = parser.parse_args()
    campaign = qa.assert_campaign_path(args.campaign)
    run = Path(os.environ["OTIS_QA_RUN"]).resolve()
    if (run.parent != campaign / "runs" or Path(os.environ["OTIS_QA_CAMPAIGN"]).resolve() != campaign
            or Path(os.environ["OTIS_QA_PROFILE"]).resolve() != run / "profile"):
        raise ValueError("fresh isolated QA run required")
    data = qa.load_campaign(campaign)
    qa.validate_campaign_membership(data)
    folder = campaign / "subsets" / "g41_pairs" / "images"
    members = folder_members(campaign, data, folder)
    proposed = bind_label_paths(_expectations(campaign / "labels" / "ai_proposals" / "pairs.csv"), members)
    owner = bind_label_paths(_expectations(campaign / "labels" / "pairs.csv"), members)
    labelled = {name for pair in proposed for name in pair}
    same = list(proposed.values()).count("SAME")
    different = list(proposed.values()).count("DIFFERENT")
    if len(members) != 41 or set(members) != labelled or not (10 <= same <= 20 and 5 <= different <= 10):
        raise ValueError("requires the approved G4.1 pair subset and proposals")
    if not set(owner) <= set(proposed):
        raise ValueError("owner labels include a pair outside the approved evaluation")
    started = time.perf_counter()
    records = _measure(folder, _settings(), run)
    if len(records) != len(members) or {r.asset.relative_path for r in records} != set(members):
        raise ValueError("fresh analysis membership changed")
    measurement_seconds = time.perf_counter() - started
    report = dict(status="NOT_VERIFIED", preset="balanced", proposals=_compare_presets(records, proposed),
                  owner_label_count=len(owner), measurement_seconds=measurement_seconds,
                  file_count=len(records), provenance="one fresh pass on exact G4.1 QA subset")
    if owner:
        report["owner_labels"] = _compare_presets(records, owner)
    if folder_members(campaign, data, folder) != members:
        raise ValueError("sources changed")
    qa.atomic_json(run / "variant-pairs.json", json_value(report))
    print("NOT_VERIFIED: fresh 41-file observations, no additional replay inference", flush=True)
    return 0


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
