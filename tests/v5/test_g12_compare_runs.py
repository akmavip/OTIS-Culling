"""Synthetic tests for the V5 evaluation comparison contract."""
import copy
import importlib
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools import qa_v5 as qa


def compare_runs(*args, **kwargs):
    module = importlib.import_module("tools.eval.compare_runs")
    return module.compare_runs(*args, **kwargs)


def row(name, outcome="KEEP", **overrides):
    data = dict(file=f"1/{name}.jpg", outcome=outcome, status="OK", reason="NO_ISSUE",
                override=None, set_id=None, representative="", state="",
                quality_evidence={}, pair_evidence={},
                source_fingerprints={fr"C:\album\1\{name}.jpg": {
                    "sha256": "e" * 64, "size_bytes": 21, "mtime_ns": 123}})
    data.update(overrides)
    return data


def result(rows, **overrides):
    data = dict(schema_version=1, mode="standard", run_kind="cold",
                count=len(rows), rows=rows, folder=r"C:\album", catalog_run_id="catalog-id",
                completion_status="COMPLETE", clean_close=True, membership_digest="a" * 64,
                identity=dict(manifest_digest="b" * 64, model_digest="c" * 64,
                              source_digest="d" * 64, git_head="e" * 40),
                settings=dict(decision_policy=dict(mode="standard", quota_strategy="hard")),
                runtime_model_problems=[], analysis_seconds=11, total_seconds=12,
                cache_hits=0, cache_misses=len(rows), inference_calls=len(rows))
    data.update(overrides)
    return data


def write_run(tmp, name, data, **overrides):
    folder = tmp / name
    folder.mkdir()
    output = folder / "result.json"
    qa.atomic_json(output, data)
    receipt = dict(name=name, status="PASS", exit_code=0, remaining_owned_pids=[],
                   identity=data["identity"], result_sha256=qa.digest(output),
                   result_status=data["completion_status"], catalog_run_id=data["catalog_run_id"],
                   duration_s=12.5, **{"pass": True})
    receipt.update(overrides)
    qa.atomic_json(folder / "receipt.json", receipt)
    return output


def test_warm_same_rows_compares_canonical_membership_and_receipts(tmp_path):
    rows = [row("a", set_id="original-set", representative="a.jpg", state="MOMENT"),
            row("b", "REJECT", set_id="original-set", representative="a.jpg", state="MOMENT")]
    reference = write_run(tmp_path, "cold", result(rows))
    renamed = [dict(item, set_id="renamed-set") for item in reversed(rows)]
    candidate = write_run(tmp_path, "warm", result(renamed, run_kind="warm",
                          cache_hits=2, cache_misses=0, inference_calls=0))
    report = compare_runs(candidate, reference)
    assert report["status"] == "PASS"
    assert report["paths_matched"] == 2
    assert report["changes"] == []
    assert report["candidate"]["actual_duration_seconds"] == 12.5
    assert report["candidate"]["cache_hits"] == 2


def test_equal_counts_cannot_hide_changed_outcome_group_or_representative(tmp_path):
    previous = [row("a", set_id="same-set", representative="a.jpg"),
                row("b", "REJECT", set_id="same-set", representative="a.jpg"), row("c")]
    current = [row("a", "REJECT", override=False, set_id="same-set", representative="c.jpg"),
               row("b"), row("c", set_id="same-set", representative="c.jpg",
                             quality_evidence={"merge_protected": True})]
    report = compare_runs(write_run(tmp_path, "warm", result(current, run_kind="warm")),
                          write_run(tmp_path, "cold", result(previous)))
    assert report["status"] == "MISMATCH"
    assert report["candidate"]["counts"] == report["reference"]["counts"]
    changed = {change["file"]: change for change in report["changes"]}
    assert {"outcome", "group", "representative", "override"} <= set(changed["1/a.jpg"]["fields"])
    assert {"group", "representative", "merge_protected"} <= set(changed["1/c.jpg"]["fields"])
    assert changed["1/a.jpg"]["candidate"]["override"] is False
    assert changed["1/c.jpg"]["candidate"]["merge_protected"] is True
    assert report["keep_to_reject"] == ["1/a.jpg"]


@pytest.mark.parametrize("defect", ["missing", "duplicate", "manifest", "bytes"])
def test_mismatched_input_never_gets_a_matched_comparison(tmp_path, defect):
    rows = [row("a"), row("b")]
    other = copy.deepcopy(rows)
    if defect == "missing":
        other.pop()
    elif defect == "duplicate":
        other[1]["file"] = "1/A.JPG"
    elif defect == "bytes":
        next(iter(other[0]["source_fingerprints"].values()))["sha256"] = "f" * 64
    data = result(other)
    if defect == "manifest":
        data["membership_digest"] = "f" * 64
    report = compare_runs(write_run(tmp_path, "candidate", data),
                          write_run(tmp_path, "reference", result(rows)))
    assert report["status"] == "INVALID"
    assert report["paths_matched"] == 0
    assert report["changes"] == []


@pytest.mark.parametrize("defect", ["exit", "remaining", "partial", "tampered", "missing"])
def test_unverified_and_failed_receipts_never_pass(tmp_path, defect):
    data = result([row("a")])
    overrides = {}
    if defect == "exit":
        overrides["exit_code"] = 15
    elif defect == "remaining":
        overrides["remaining_owned_pids"] = [123]
    elif defect == "partial":
        data["completion_status"] = "INCOMPLETE"
    candidate = write_run(tmp_path, "candidate", data, **overrides)
    if defect == "tampered":
        data["analysis_seconds"] = 999
        qa.atomic_json(candidate, data)
    elif defect == "missing":
        candidate.with_name("receipt.json").unlink()
    report = compare_runs(candidate, write_run(tmp_path, "reference", result([row("a")])))
    assert report["status"] in {"INVALID", "NOT_VERIFIED"}
    assert report["paths_matched"] == 0


def test_reports_standard_cap_using_ok_status_and_original_source_disposition(tmp_path):
    rows = [row(str(i)) for i in range(8)]
    rows.extend([row("source", "TECH", reason="PAIR_CONFLICT", issues=["PAIR_CONFLICT"]),
                 row("merge", "REVIEW", quality_evidence={
                     "merge_protected": True, "quota_report": {"protected_review": 1}}),
                 row("confirmed", "REVIEW"), row("broken", "TECH", status="UNREADABLE")])
    report = compare_runs(write_run(tmp_path, "candidate", result(rows)),
                          write_run(tmp_path, "reference", result(rows)))
    summary = report["candidate"]
    assert summary["counts"] == {"KEEP": 8, "REVIEW": 2, "REJECT": 0, "TECH": 1, "SOURCE": 1}
    assert summary["n_ok"] == 11
    assert summary["quota"] == {"limit": 1, "review_count": 2, "protected_review": 1,
                                "status": "QUOTA_CONFLICT"}


def test_historical_baseline_matches_absolute_paths_with_limited_provenance(tmp_path):
    rows = [row("a", "REJECT"), row("b")]
    reference = tmp_path / "dot4-1.json"
    qa.atomic_json(reference, {"folder": r"C:\album\1", "seconds": 13,
                              "rows": [{"file": "A.JPG", "outcome": "KEEP"},
                                       {"file": "b.jpg", "outcome": "REJECT"}]})
    candidate = write_run(tmp_path, "candidate", result(rows))
    labels = [{"folder": r"C:\album\1", "file": "a.jpg", "verdict": "KEEP"},
              {"folder": r"C:\album\1", "file": "b.jpg", "verdict": "REJECT"},
              {"folder": r"C:\album\1", "file": "c.jpg", "verdict": ""},
              {"folder": r"C:\other", "file": "a.jpg", "verdict": "REJECT"}]
    report = compare_runs(candidate, reference, labels)
    assert report["status"] == "LIMITED"
    assert report["paths_matched"] == 2
    assert report["reference"]["n_ok"] is None
    assert report["keep_to_reject"] == ["1/a.jpg"]
    assert report["labels"] == {"covered": 2, "total": 2,
                                "false_keep": ["1/b.jpg"], "false_reject": ["1/a.jpg"]}


def test_distinct_policies_compare_without_asserting_parity(tmp_path):
    candidate = write_run(tmp_path, "cautious", result(
        [row("a", "REVIEW")], mode="cautious", run_kind="reclassify", inference_calls=0))
    reference = write_run(tmp_path, "standard", result([row("a")]))
    report = compare_runs(candidate, reference)
    assert report["status"] == "COMPARED"
    assert report["candidate"]["quota"] is None
    assert report["changes"][0]["fields"] == ["outcome"]
