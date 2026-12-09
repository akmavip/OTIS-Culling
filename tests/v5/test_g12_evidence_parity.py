"""Matched outcomes cannot establish measurement parity for a Standard warm run."""
from copy import deepcopy
from pathlib import Path

import pytest

from test_g12_compare_runs import compare_runs, result, row, write_run
from tools.eval.run_folder import row_for


def observation():
    photo = row("a", set_id="cold-set", representative="a.jpg", state="MOMENT")
    photo["face_evidence"] = {
        "schema_version": "face-observations-v1", "model_sha256": "c" * 64,
        "model_provider": "CPU", "face_observations": [{
            "face_id": "face-0", "face_region": [.2, .2, .3, .3],
            "validity": "VALID", "measurement": "LANDMARKS", "ear": .26,
            "visibility_measured": {"eyes": True}, "eye_gaze_measured": {"valid": True},
        }],
    }
    photo["quality_evidence"] = {
        "review_quota": {"band": "CAPPED", "original_reasons": ["BLUR", "DARK_IMAGE"]},
        "variant_observation": {"version": 1, "status": "MEASURED", "size": [80, 60],
                                "people": [{"face_index": 0, "pose": {"15": [.1, .2, .9]}}]},
        "subject_quality_raw_v5": {"version": 1, "regions": {
            "face-0": {"kind": "face", "box": [.2, .2, .3, .3],
                       "focus": {"state": "VALID", "value": 64}}}},
        "edge_regions": [{"version": 1, "object_id": "body-0", "region": "BODY",
                          "status": "CONFIRMED", "box": [0, .1, .1, .4]}],
        "burst_v3": {"scene_id": "cold-scene", "set_id": "cold-set",
                     "pair_evidence_version": 1, "pair_evidence": {
                         "peer-asset-id": {"verdict": "AMBIGUOUS", "reason": "geometry_unverified",
                                           "geometry": {"status": "UNKNOWN"}}}},
    }
    return photo


def comparison(tmp_path, current, before):
    cold = write_run(tmp_path, "cold", result([before]))
    warm = write_run(tmp_path, "warm", result([current], run_kind="warm",
                     cache_hits=1, cache_misses=0, inference_calls=0))
    return compare_runs(warm, cold)


@pytest.mark.parametrize(("path", "replacement", "field"), [
    (("face_evidence", "face_observations", 0, "ear"), .10, "face_evidence"),
    (("face_evidence", "face_observations", 0, "visibility_measured"), {}, "face_evidence"),
    (("quality_evidence", "variant_observation", "people", 0, "pose"), {}, "variant_observation"),
    (("quality_evidence", "subject_quality_raw_v5", "regions", "face-0", "focus", "value"),
     17, "subject_quality_raw_v5"),
    (("quality_evidence", "edge_regions", 0, "status"), "SUSPECT", "edge_regions"),
    (("quality_evidence", "burst_v3", "pair_evidence", "peer-asset-id", "geometry"),
     {"status": "VERIFIED"}, "pair_evidence"),
    (("quality_evidence", "review_quota", "band"), "REVIEW", "quota_band"),
    (("quality_evidence", "review_quota", "original_reasons"), ["BLUR"], "quota_original_reasons"),
])
def test_warm_reports_semantic_evidence_loss_without_a_decision_change(tmp_path, path, replacement, field):
    before = observation()
    current = deepcopy(before)
    node = current
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = replacement
    report = comparison(tmp_path, current, before)
    assert report["candidate"]["counts"] == report["reference"]["counts"]
    assert report["status"] == "MISMATCH"
    assert [(change["file"], change["fields"]) for change in report["changes"]] == [("1/a.jpg", [field])]


def test_diagnostic_time_and_ephemeral_group_ids_do_not_break_parity(tmp_path):
    before = observation()
    current = deepcopy(before)
    current["set_id"] = "new-set"
    current["quality_evidence"]["burst_v3"].update(scene_id="new-scene", set_id="new-set")
    current["pair_evidence"] = deepcopy(current["quality_evidence"]["burst_v3"])
    current["diagnostics"] = ["RAW_OBSERVATION_LOOKUP"]
    current["quality_evidence"]["preview_elapsed_ms"] = 31
    current["face_evidence"]["face_observations"][0]["display_color"] = "yellow"
    current["quality_evidence"]["review_quota"]["original_reasons"].reverse()
    assert comparison(tmp_path, current, before)["status"] == "PASS"


def test_row_export_prefers_real_quota_record_and_keeps_legacy_fallback():
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis

    path = Path("a.jpg")
    record = PhotoAnalysis(PhotoAsset("a", path, path.parent, "a.jpg"), PhotoDecision("a"))
    record.quality_evidence = {"review_quota": {"band": "CAPPED"}, "quota_band": "OUTSIDE"}
    assert row_for(record)["quota_band"] == "CAPPED"
    del record.quality_evidence["review_quota"]
    assert row_for(record)["quota_band"] == "OUTSIDE"
