"""Non-Qt logic tests for v11.5 banquet table coverage rescue (v11.6 update)."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from otis_culling.core import policy_disposition
from otis_culling.culling import table_coverage as tc

PROFILE = {"id": "otis", "mode": "less_review", "policy_version": 1,
           "version": 1, "delivery_selector_version": 4}
SETTINGS = SimpleNamespace(
    workflow_version=3, blur_sensitivity=50,
    decision_policy={"id": "otis", "mode": "less_review",
                     "delivery_selector_version": 4})


def face(fid, cx, cy, width_px, eye="OPEN"):
    w = width_px / 4000.0
    return {"face_id": fid, "face_region": [cx - w / 2, cy - w / 2, w, w],
            "face_width_px": width_px, "validity": "VALID",
            "significance": "SUBJECT", "eye_status": eye,
            "posed_closed": False, "normalized_face_blur": 0.20}


def table_faces(closed=()):
    faces = []
    for i in range(8):
        cx = 0.15 + 0.1 * i
        cy = 0.35 + (0.4 if i % 2 else 0.0)
        width = 40 + 10 * i
        faces.append(face(f"face-{i}", cx, cy, width,
                          eye="CLOSED" if f"face-{i}" in closed else "OPEN"))
    return faces


def standing_faces():
    return [face(f"face-{i}", 0.15 + 0.1 * i, 0.45, 100 + (i % 3) * 5)
            for i in range(8)]


def record(asset_id, seconds, faces, action="reject", winning="EYES_CLOSED",
           rules=None, override=None):
    if rules is None:
        rules = [] if action == "keep" else [
            {"code": winning, "applies": True, "sufficient": True,
             "enabled": True, "action": "reject"}]
    decision = SimpleNamespace(asset_id=asset_id, override=override,
                               issues=set(), auto_keep=(action == "keep"),
                               group_id=None, machine_rank=None, reason_codes=[])
    quality = {"policy_result": {"profile": dict(PROFILE), "action": action,
                                 "winning": winning, "rules": rules},
               "burst_v3": {}}
    asset = SimpleNamespace(
        asset_id=asset_id, root="root", path=Path("root") / f"{asset_id}.ARW",
        capture_clock={"version": 1, "seconds": float(seconds) + 1_700_000_000.0,
                       "stream": "s" * 64, "kind": "LOCAL"})
    return SimpleNamespace(asset=asset, status="OK", decision=decision,
                           face_evidence={"face_observations": faces},
                           quality_evidence=quality, diagnostics=[])


def test_detector_distinguishes_table_from_standing():
    assert tc.is_table_photo(record("A", 0, table_faces()))
    assert not tc.is_table_photo(record("B", 0, standing_faces()))
    assert not tc.is_table_photo(record("C", 0, table_faces()[:4]))


def test_wrapper_transparent_without_marker():
    rec = record("A", 0, table_faces())
    assert policy_disposition(rec.status, rec.decision, rec.quality_evidence) == (
        "reject", "EYES_CLOSED")
    rec.quality_evidence["table_coverage"] = {"version": 1, "cluster": "tc-x",
                                               "role": "member"}
    assert policy_disposition(rec.status, rec.decision, rec.quality_evidence) == (
        "reject", "EYES_CLOSED")


def test_rescued_marker_flips_to_review_but_override_wins():
    rec = record("A", 0, table_faces())
    rec.quality_evidence["table_coverage"] = {"version": 1, "cluster": "tc-x",
                                               "role": "rescued"}
    assert policy_disposition(rec.status, rec.decision, rec.quality_evidence) == (
        "review", "TABLE_COVERAGE_REVIEW")
    rec.decision.override = False
    assert policy_disposition(rec.status, rec.decision, rec.quality_evidence) == (
        "reject", "MANUAL")


def test_guest_edge_marker_requires_sole_edge_rule():
    rules = [{"code": "EDGE_INTRUDER", "applies": True, "sufficient": True,
              "enabled": True, "action": "reject"}]
    rec = record("A", 0, table_faces(), winning="EDGE_INTRUDER", rules=rules)
    rec.quality_evidence["table_coverage"] = {"version": 1, "cluster": "tc-x",
                                               "role": "guest_edge"}
    assert policy_disposition(rec.status, rec.decision, rec.quality_evidence) == (
        "keep", "TABLE_COVERAGE_GUEST_EDGE")
    rec.quality_evidence["policy_result"]["rules"] = rules + [
        {"code": "BLUR", "applies": True, "sufficient": True,
         "enabled": True, "action": "reject"}]
    assert policy_disposition(rec.status, rec.decision, rec.quality_evidence) == (
        "reject", "EDGE_INTRUDER")


def test_apply_rescues_every_rescuable_table_photo():
    # v11.6: rescue is per-photo; every rescuable table reject is raised.
    recs = [record("A", 0, table_faces(closed={"face-3"})),
            record("B", 30, table_faces(closed={"face-3", "face-4"})),
            record("C", 60, table_faces(closed={"face-3"}))]
    summary = tc.apply_table_coverage(recs, SETTINGS)
    assert summary["clusters"] == 1 and len(summary["rescued"]) == 3
    for rec in recs:
        assert rec.quality_evidence["table_coverage"]["role"] == "rescued"
        assert rec.quality_evidence["policy_result"]["final_action"] == "review"
        assert rec.quality_evidence["policy_result"]["final_reason"] == (
            "TABLE_COVERAGE_REVIEW")


def test_apply_rescues_despite_sibling_keep():
    # v11.6: a sibling keep no longer blocks rescue (no signal can verify
    # that the keep covers the same table).
    recs = [record("A", 0, table_faces(closed={"face-3"})),
            record("B", 30, table_faces(), action="keep",
                   winning="NO_CONFIRMED_DEFECT"),
            record("C", 60, table_faces(closed={"face-3"}))]
    summary = tc.apply_table_coverage(recs, SETTINGS)
    assert summary["rescued"] == ["A", "C"]


def test_apply_no_rescue_for_non_rescuable_combo():
    rules = [{"code": "BLUR", "applies": True, "sufficient": True,
              "enabled": True, "action": "reject"},
             {"code": "SAME_MOMENT", "applies": True, "sufficient": True,
              "enabled": True, "action": "reject"}]
    recs = [record("A", 0, table_faces(), winning="BLUR", rules=rules)]
    summary = tc.apply_table_coverage(recs, SETTINGS)
    assert summary["rescued"] == []
    assert recs[0].quality_evidence["table_coverage"]["role"] == "member"
    assert policy_disposition(recs[0].status, recs[0].decision,
                              recs[0].quality_evidence) == ("reject", "BLUR")


def test_apply_ignores_non_table_photos():
    recs = [record("A", 0, standing_faces()),
            record("B", 30, standing_faces()),
            record("C", 60, standing_faces())]
    summary = tc.apply_table_coverage(recs, SETTINGS)
    assert summary["clusters"] == 0 and summary["rescued"] == []
    assert all("table_coverage" not in r.quality_evidence for r in recs)


def test_guest_edge_confirmed_by_vector_match():
    edge_rules = [{"code": "EDGE_INTRUDER", "applies": True, "sufficient": True,
                   "enabled": True, "action": "reject"}]
    edge_faces = table_faces() + [face("face-edge", 0.97, 0.5, 60)]
    edge = record("A", 0, edge_faces, winning="EDGE_INTRUDER", rules=edge_rules)
    edge.quality_evidence["edge_regions"] = [
        {"code": "EDGE_INTRUDER", "status": "CONFIRMED", "region": "face",
         "object_id": "face-edge"}]
    sibling = record("B", 30, table_faces() + [face("face-9", 0.5, 0.5, 60)],
                     action="keep", winning="NO_CONFIRMED_DEFECT")
    vec = np.ones(128, dtype="<f4")
    vectors = {"A": {"face-edge": vec}, "B": {"face-9": vec}}

    class FakeIdentity:
        def collect(self, rec, requested_face_ids=None):
            return dict(vectors.get(rec.asset.asset_id, {}))

    summary = tc.apply_table_coverage([edge, sibling], SETTINGS, FakeIdentity())
    assert summary["guest_edge"] == ["A"]
    assert edge.quality_evidence["table_coverage"]["role"] == "guest_edge"
    assert edge.quality_evidence["policy_result"]["final_action"] == "keep"


def test_stale_marker_is_stripped():
    rec = record("A", 0, standing_faces())
    rec.quality_evidence["table_coverage"] = {"version": 1, "cluster": "tc-old",
                                              "role": "rescued"}
    rec.quality_evidence["group_edge_review"] = {"version": 1, "role": "review"}
    tc.apply_table_coverage([rec], SETTINGS)
    assert "table_coverage" not in rec.quality_evidence
    assert "group_edge_review" not in rec.quality_evidence


def _edge_record(asset_id, seconds, corner_faces):
    edge_rules = [{"code": "EDGE_INTRUDER", "applies": True, "sufficient": True,
                   "enabled": True, "action": "reject"}]
    faces = table_faces() + [face("face-edge", 0.97, 0.5, 60)]
    rec = record(asset_id, seconds, faces, winning="EDGE_INTRUDER",
                 rules=edge_rules)
    rec.quality_evidence["edge_regions"] = [
        {"code": "EDGE_INTRUDER", "status": "CONFIRMED", "region": "face",
         "object_id": "face-edge"}]
    return rec


def _corner_sibling(asset_id, seconds, with_corner=True):
    faces = table_faces()
    if with_corner:
        faces = faces + [face("face-corner", 0.96, 0.5, 60)]
    return record(asset_id, seconds, faces, action="keep",
                  winning="NO_CONFIRMED_DEFECT")


def test_guest_edge_confirmed_by_stability():
    # v11.6 CAL-4: the edge face holds the same corner in >= 2 siblings.
    edge = _edge_record("A", 0, True)
    sibs = [_corner_sibling("B", 30), _corner_sibling("C", 60)]
    summary = tc.apply_table_coverage([edge] + sibs, SETTINGS)
    assert summary["guest_edge"] == ["A"]
    assert edge.quality_evidence["table_coverage"]["role"] == "guest_edge"
    assert edge.quality_evidence["policy_result"]["final_action"] == "keep"


def test_guest_edge_abstains_with_one_stable_sibling():
    # Only one sibling shows the edge face at the same corner: the guest
    # is not confirmed, so the photo falls through to rescue (review).
    edge = _edge_record("A", 0, True)
    sibs = [_corner_sibling("B", 30), _corner_sibling("C", 60, with_corner=False)]
    summary = tc.apply_table_coverage([edge] + sibs, SETTINGS)
    assert summary["guest_edge"] == []
    assert edge.quality_evidence["table_coverage"]["role"] == "rescued"
    assert edge.quality_evidence["policy_result"]["final_action"] == "review"


def _group_record(asset_id, seconds, n_faces, rules=None):
    if rules is None:
        rules = [{"code": "EDGE_INTRUDER", "applies": True, "sufficient": True,
                  "enabled": True, "action": "reject"}]
    return record(asset_id, seconds, standing_faces()[:n_faces],
                  winning="EDGE_INTRUDER", rules=rules)


def test_group_edge_review_fires_for_three_faces_not_two():
    three = _group_record("A", 0, 3)
    two = _group_record("B", 30, 2)
    summary = tc.apply_table_coverage([three, two], SETTINGS)
    assert summary["group_edge"] == ["A"]
    assert three.quality_evidence["group_edge_review"]["role"] == "review"
    assert three.quality_evidence["policy_result"]["final_action"] == "review"
    assert three.quality_evidence["policy_result"]["final_reason"] == (
        "GROUP_EDGE_REVIEW")
    assert "group_edge_review" not in two.quality_evidence
    assert policy_disposition(two.status, two.decision,
                              two.quality_evidence) == ("reject", "EDGE_INTRUDER")


def test_group_edge_review_needs_sole_edge_rule():
    rules = [{"code": "EDGE_INTRUDER", "applies": True, "sufficient": True,
              "enabled": True, "action": "reject"},
             {"code": "BLUR", "applies": True, "sufficient": True,
              "enabled": True, "action": "reject"}]
    rec = _group_record("A", 0, 3, rules=rules)
    summary = tc.apply_table_coverage([rec], SETTINGS)
    assert summary["group_edge"] == []
    assert "group_edge_review" not in rec.quality_evidence


def test_wrapper_group_marker():
    rec = _group_record("A", 0, 3)
    rec.quality_evidence["group_edge_review"] = {"version": 1, "role": "review"}
    assert policy_disposition(rec.status, rec.decision, rec.quality_evidence) == (
        "review", "GROUP_EDGE_REVIEW")
    rec.quality_evidence["policy_result"]["rules"] = rec.quality_evidence[
        "policy_result"]["rules"] + [
        {"code": "BLUR", "applies": True, "sufficient": True,
         "enabled": True, "action": "reject"}]
    assert policy_disposition(rec.status, rec.decision, rec.quality_evidence) == (
        "reject", "EDGE_INTRUDER")
