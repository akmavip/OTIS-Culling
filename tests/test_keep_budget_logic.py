"""Non-Qt logic tests for v11.8 keep budget (plan 2026-12-08-otis-v11-8-keep-budget)."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from otis_culling.core import PhotoDecision, policy_disposition
from otis_culling.culling import keep_budget as kb

PROFILE = {"id": "otis", "mode": "less_review", "policy_version": 1,
           "version": 1, "delivery_selector_version": 4}
OPTIONS = {"enabled": True, "per_series_cap": 2, "target_min_percent": 25,
           "target_max_percent": 100, "series_gap_s": 45, "series_max_span_s": 180}


def settings(**over):
    return SimpleNamespace(workflow_version=3,
                           decision_policy=dict(PROFILE, keep_budget=dict(OPTIONS, **over)))


def rec(aid, t, *, action="keep", subj=1, color=(150.0, 120.0, 100.0), phash=b"\x00" * 32,
        sharp=100.0, override=None, protected=None):
    decision = PhotoDecision(asset_id=aid, override=override, auto_keep=action == "keep")
    winning = "NO_ISSUE" if action == "keep" else "EYES_CLOSED"
    quality = {"policy_result": {"profile": dict(PROFILE), "action": action, "winning": winning,
                                 "rules": [] if action == "keep" else [
                                     {"code": winning, "applies": True, "sufficient": True,
                                      "enabled": True, "action": action}]},
               "burst_v3": {}, "subject_context": {"face_ids": [f"f{i}" for i in range(subj)]}}
    if protected:
        quality[protected] = {"version": 1, "role": "member"}
    clock = None if t is None else {"version": 1, "seconds": 1_700_000_000.0 + t, "kind": "LOCAL"}
    asset = SimpleNamespace(asset_id=aid, path=Path(f"{aid}.ARW"), capture_clock=clock)
    return SimpleNamespace(asset=asset, status="OK", decision=decision, sharpness=sharp,
                           phash=phash, color_signature=color + (1.0, 1.0, 1.0),
                           face_evidence={"face_observations": []}, quality_evidence=quality,
                           diagnostics=[], face_count=subj, workflow_version=3)


def by_sharpness(members, _settings):
    return [r.asset.asset_id for r in sorted(members, key=lambda r: (-r.sharpness, r.asset.asset_id))]


def run(records, **over):
    return kb.apply_keep_budget(records, settings(**over), rank=by_sharpness)


def final(r):
    return policy_disposition(r.status, r.decision, r.quality_evidence)


def names(series):
    return [[r.asset.asset_id for r in s] for s in series]


def test_series_split_rules():
    rows = [rec("a", 0), rec("b", 44), rec("c", 90)]          # 44 joins, 46 breaks
    assert names(kb.build_series(rows, 45, 180)) == [["a", "b"], ["c"]]
    rows = [rec("a", 0), rec("b", 5, color=(250.0, 220.0, 200.0))]
    assert names(kb.build_series(rows, 45, 180)) == [["a"], ["b"]]
    rows = [rec("a", 0), rec("b", 5), rec("c", 10, subj=2), rec("d", 15)]   # single 2-person frame
    assert names(kb.build_series(rows, 45, 180)) == [["a", "b", "c", "d"]]
    rows = [rec("a", 0), rec("b", 5), rec("c", 10, subj=2), rec("d", 15, subj=2)]
    assert names(kb.build_series(rows, 45, 180)) == [["a", "b"], ["c", "d"]]
    rows = [rec("a", 0), rec("b", 30), rec("c", 60), rec("d", 104), rec("e", 134), rec("f", 164), rec("g", 194)]
    # 194 s span > 180 splits at the largest internal gap (c|d, 44 s)
    assert names(kb.build_series(rows, 45, 180)) == [["a", "b", "c"], ["d", "e", "f", "g"]]


def test_cap_and_floor():
    rows = [rec(x, i * 5, sharp=100 - i) for i, x in enumerate("abcde")]
    summary = run(rows)
    assert [final(r)[0] for r in rows] == ["keep", "keep", "reject", "reject", "reject"]
    assert final(rows[2]) == ("reject", kb.REASON)
    assert rows[2].quality_evidence[kb.KEY]["cause"] == "CAP"
    assert rows[2].quality_evidence[kb.KEY]["anchor_id"] == "a"
    assert summary["floor"] == 1 and summary["keep_after"] == 2 and summary["reserved_cap"] == 3


def test_ceiling_trims_extras_most_similar_first():
    near, far = b"\x00" * 31 + b"\x01", b"\xff" * 32
    rows = [rec("a1", 0, sharp=10), rec("a2", 5, sharp=9, phash=near),
            rec("b1", 100, sharp=10), rec("b2", 105, sharp=9, phash=far),
            rec("c1", 200, sharp=10), rec("c2", 205, sharp=9, phash=near),
            *(rec(f"x{i}", 400 + i * 100, action="reject") for i in range(4))]
    summary = run(rows, target_max_percent=50)               # 10 photos -> limit 5
    kept = {r.asset.asset_id for r in rows if final(r)[0] == "keep"}
    # a2 and c2 tie on similarity and quality; asset_id breaks the tie, b2 (least similar) survives
    assert kept == {"a1", "b1", "c1", "b2", "c2"}
    assert rows[1].quality_evidence[kb.KEY]["cause"] == "CEILING"
    assert summary["reserved_ceiling"] == 1 and summary["keep_after"] == 5


def test_protected_only_series():
    rows = [rec("t1", 0, protected="table_coverage"), rec("t2", 5, protected="table_toast"),
            rec("t3", 10, protected="table_coverage")]
    summary = run(rows, target_max_percent=5, target_min_percent=1)
    assert all(final(r)[0] == "keep" for r in rows)
    assert summary["floor"] == 0 and summary["protected"] == 3 and summary["over_ceiling"] is True


def test_missing_clock_and_hash():
    rows = [rec("a", None, phash=None), rec("b", None, phash=None)]
    rows[0].color_signature = None
    summary = run(rows)
    assert all(final(r)[0] == "keep" for r in rows)
    assert summary["series"] == 2


def test_ceiling_below_floor():
    rows = [rec(x, i * 100) for i, x in enumerate("abcd")]
    summary = run(rows, target_max_percent=5, target_min_percent=1)
    assert all(final(r)[0] == "keep" for r in rows)
    assert summary["over_ceiling"] is True and summary["keep_after"] == 4


def test_review_and_reject_untouched():
    rows = [rec("a", 0), rec("b", 5, action="review"), rec("c", 10, action="reject"), rec("d", 15, sharp=1)]
    run(rows, per_series_cap=1)
    assert final(rows[1])[0] == "review" and final(rows[2]) == ("reject", "EYES_CLOSED")
    assert kb.KEY not in rows[1].quality_evidence and kb.KEY not in rows[2].quality_evidence
    assert final(rows[3]) == ("reject", kb.REASON)


def test_disabled_clears_markers():
    rows = [rec("a", 0), rec("b", 5, sharp=1)]
    run(rows, per_series_cap=1)
    assert final(rows[1]) == ("reject", kb.REASON)
    assert run(rows, enabled=False) is None
    assert kb.KEY not in rows[1].quality_evidence and final(rows[1])[0] == "keep"


def test_disabled_or_absent_is_identity():
    r = rec("a", 0)
    r.quality_evidence[kb.KEY] = {"version": 1, "role": "reserve", "series_id": "s", "position": 2}
    r.quality_evidence["policy_result"]["profile"]["delivery_selector_version"] = 3
    assert final(r)[0] == "keep"


def test_reserve_disposition():
    r = rec("a", 0)
    r.quality_evidence[kb.KEY] = {"version": 1, "role": "reserve", "series_id": "s", "position": 2}
    assert final(r) == ("reject", kb.REASON)


def test_manual_keep_beats_reserve():
    r = rec("a", 0, override=True)
    r.quality_evidence[kb.KEY] = {"version": 1, "role": "reserve", "series_id": "s", "position": 2}
    assert final(r)[0] == "keep"


def test_validate_keep_budget():
    from otis_culling.domain.settings import (KEEP_BUDGET_DEFAULTS, SettingsValidationError,
                                              validate_keep_budget_options)
    validate_keep_budget_options(KEEP_BUDGET_DEFAULTS)
    assert KEEP_BUDGET_DEFAULTS == {"enabled": True, "per_series_cap": 2, "target_min_percent": 25,
                                    "target_max_percent": 30, "series_gap_s": 45, "series_max_span_s": 180}
    for bad in ({"per_series_cap": 0}, {"target_min_percent": 40}, {"series_gap_s": 200},
                {"series_max_span_s": 40, "series_gap_s": 45}, {"enabled": 1}):
        with pytest.raises(SettingsValidationError):
            validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS, **bad))
    with pytest.raises(SettingsValidationError):
        validate_keep_budget_options({"enabled": True})


def test_factory_snapshot_v4_has_keep_budget_defaults():
    # v11.11 PD-05: new factory snapshots carry keep budget v2 (no per-series options).
    import sqlite3
    from otis_culling.domain.settings import KEEP_BUDGET_DEFAULTS_V8, validate_decision_policy
    from otis_culling.otis_profiles import FACTORY, ProfileStore, factory_delivery_only
    db = sqlite3.connect(":memory:")
    store = ProfileStore(db, SimpleNamespace(), ui_less_review_default=True, enable_shoot_v4=True)
    snap = store.snapshot(FACTORY, "less_review")
    assert snap["keep_budget"] == KEEP_BUDGET_DEFAULTS_V8  # v11.19 T1 (v7 in v11.17) (v6 in v11.16, v5 in v11.15)
    validate_decision_policy(snap)
    draft = dict(snap, keep_budget=dict(snap["keep_budget"], target_max_percent=35))
    assert factory_delivery_only(snap, draft)
    store.save_factory_delivery(draft, expected=snap)
    assert store.snapshot(FACTORY, "less_review")["keep_budget"]["target_max_percent"] == 35
    assert "keep_budget" not in store.snapshot(FACTORY, "automatic")


def test_indexed_photo_reserve_category():
    from otis_culling.desktop.review_filters import ReviewFilterIndex, indexed_photo
    rows = [rec("a", 0), rec("b", 5, sharp=1), rec("c", 10, action="reject")]
    run(rows, per_series_cap=1)
    assert indexed_photo(rows[1]).category == "RESERVE"
    index = ReviewFilterIndex()
    for r in rows:
        index.update(r)
    assert index.counts["RESERVE"]["ANY"] == 1
    assert index.counts["REJECT"]["ANY"] == 1 and index.counts["KEEP"]["ANY"] == 1


def test_budget_status_text():
    rows = [rec("a", 0), rec("b", 5, sharp=1)]
    run(rows, per_series_cap=1)
    assert kb.budget_status(rows) == "Ngân sách: Đạt 1/2 (50.0%) · Dự phòng 1"
    assert kb.budget_status([rec("z", 0)]) == ""


def test_stored_final_action_synced():
    # Final review finding: policy_result.final_action/final_reason must follow the budget,
    # like table_coverage does, so diagnostics and dialogs reading the stored field agree.
    rows = [rec("a", 0), rec("b", 5, sharp=1)]
    for r in rows:
        r.quality_evidence["policy_result"].update(final_action="keep", final_reason="NO_ISSUE")
    run(rows, per_series_cap=1)
    assert rows[1].quality_evidence["policy_result"]["final_action"] == "reject"
    assert rows[1].quality_evidence["policy_result"]["final_reason"] == kb.REASON
    assert rows[0].quality_evidence["policy_result"]["final_action"] == "keep"
    run(rows, enabled=False)
    assert rows[1].quality_evidence["policy_result"]["final_action"] == "keep"
