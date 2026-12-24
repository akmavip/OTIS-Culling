"""Non-Qt tests for v11.11 keep budget v2 (plan 2026-12-08-otis-v11-11-keep-budget-similarity)."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from otis_culling.core import PhotoDecision, policy_disposition
from otis_culling.culling import keep_budget as kb

PROFILE = {"id": "otis", "mode": "less_review", "policy_version": 1,
           "version": 1, "delivery_selector_version": 4}
V1 = {"enabled": True, "per_series_cap": 2, "target_min_percent": 25,
      "target_max_percent": 100, "series_gap_s": 45, "series_max_span_s": 180}
V2 = {"version": 2, "enabled": True, "target_max_percent": 100, "target_min_percent": 1}
PAIR = [(0.40, 0.40, 0.05, 0.05), (0.50, 0.40, 0.05, 0.05)]       # two faces side by side
PAIR_ZOOMED = [(0.30, 0.30, 0.10, 0.10), (0.50, 0.30, 0.10, 0.10)]  # same layout, 2x zoom
PAIR_OTHER = [(0.40, 0.40, 0.05, 0.05), (0.42, 0.20, 0.05, 0.05)]   # one behind the other


def ph(bits):
    """256-bit hash with the first ``bits`` bits set: distance(ph(a), ph(b)) == |a - b|."""
    return int("1" * bits + "0" * (256 - bits), 2).to_bytes(32, "big")


def settings(options=None, **over):
    return SimpleNamespace(workflow_version=3,
                           decision_policy=dict(PROFILE, keep_budget=dict(options or V2, **over)))


def rec(aid, t, *, action="keep", bits=0, gid=None, faces=None, sharp=100.0, override=None,
        protected=None, color=(150.0, 120.0, 100.0)):
    decision = PhotoDecision(asset_id=aid, override=override, auto_keep=action == "keep", group_id=gid)
    winning = "NO_ISSUE" if action == "keep" else "EYES_CLOSED"
    quality = {"policy_result": {"profile": dict(PROFILE), "action": action, "winning": winning,
                                 "rules": [] if action == "keep" else [
                                     {"code": winning, "applies": True, "sufficient": True,
                                      "enabled": True, "action": action}]},
               "burst_v3": {}, "subject_context": {"face_ids": []}}
    if faces is not None:
        quality["delivery_roster_v9"] = {"faces": {f"f{i}": list(b) for i, b in enumerate(faces)}}
    if protected:
        quality[protected] = {"version": 1, "role": "member"}
    clock = None if t is None else {"version": 1, "seconds": 1_700_000_000.0 + t, "kind": "LOCAL"}
    asset = SimpleNamespace(asset_id=aid, path=Path(f"{aid}.ARW"), capture_clock=clock,
                            width=6000, height=4000)
    return SimpleNamespace(asset=asset, status="OK", decision=decision, sharpness=sharp,
                           phash=ph(bits), color_signature=color + (1.0, 1.0, 1.0),
                           face_evidence={"face_observations": []}, quality_evidence=quality,
                           diagnostics=[], face_count=len(faces or ()), workflow_version=3)


def by_sharpness(members, _settings):
    return [r.asset.asset_id for r in sorted(members, key=lambda r: (-r.sharpness, r.asset.asset_id))]


def run(records, options=None, **over):
    return kb.apply_keep_budget(records, settings(options, **over), rank=by_sharpness)


def final(r):
    return policy_disposition(r.status, r.decision, r.quality_evidence)


def kept(rows):
    return {r.asset.asset_id for r in rows if final(r)[0] == "keep"}


def marker(r):
    return r.quality_evidence[kb.KEY2]


def rejects(n, start=10_000):
    return [rec(f"x{i}", start + i * 1000, action="reject") for i in range(n)]


def test_phash_duplicate_reserved_with_anchor():
    rows = [rec("a", 0, sharp=10), rec("b", 1, bits=10, sharp=9)]
    summary = run(rows)
    assert kept(rows) == {"a"} and final(rows[1]) == ("reject", kb.REASON)
    assert marker(rows[1]) == {"version": 2, "role": "reserve", "cause": "SIMILAR", "signal": "PHASH",
                               "anchor_id": "a", "anchor_name": "a.ARW"}
    assert marker(rows[0])["role"] == "keep" and kb.KEY not in rows[0].quality_evidence
    assert summary["version"] == 2 and summary["reserved_similar"] == 1 and summary["reserved_phash"] == 1


def test_distinct_moments_all_kept():
    rows = [rec(x, i * 5, bits=i * 60) for i, x in enumerate("abcde")]   # pairwise distance >= 60
    summary = run(rows)
    assert kept(rows) == set("abcde") and summary["keep_after"] == 5


def test_cross_series_duplicate_reserved():
    # 0.7 s apart but a background jump: v1 split these into two series and kept both.
    rows = [rec("a", 0, sharp=10), rec("b", 0.7, bits=20, sharp=9, color=(250.0, 220.0, 200.0))]
    run(rows)
    assert kept(rows) == {"a"} and marker(rows[1])["anchor_id"] == "a"


def test_similarity_window_limits():
    rows = [rec("a", 0, sharp=10), rec("b", 121, sharp=9)]           # identical hash, 121 s apart
    run(rows)
    assert kept(rows) == {"a", "b"}


def test_zoom_variant_layout_same_group():
    rows = [rec("a", 0, bits=0, gid="g", faces=PAIR, sharp=10),
            rec("b", 5, bits=130, gid="g", faces=PAIR_ZOOMED, sharp=9)]
    summary = run(rows)
    assert kept(rows) == {"a"}
    assert marker(rows[1])["signal"] == "LAYOUT" and summary["reserved_layout"] == 1


def test_layout_requires_same_group():
    for gid_b in ("h", None):
        rows = [rec("a", 0, bits=0, gid="g", faces=PAIR, sharp=10),
                rec("b", 5, bits=130, gid=gid_b, faces=PAIR_ZOOMED, sharp=9)]
        run(rows)
        assert kept(rows) == {"a", "b"}
    rows = [rec("a", 0, bits=0, gid="g", faces=PAIR, sharp=10),          # same group, other pose
            rec("b", 5, bits=130, gid="g", faces=PAIR_OTHER, sharp=9)]
    run(rows)
    assert kept(rows) == {"a", "b"}
    rows = [rec("a", 0, bits=0, gid="g", faces=PAIR, sharp=10),          # same group, beyond 30 s
            rec("b", 31, bits=130, gid="g", faces=PAIR_ZOOMED, sharp=9)]
    run(rows)
    assert kept(rows) == {"a", "b"}


def test_no_transitive_reserve():
    rows = [rec("a", 0, bits=0, sharp=10), rec("b", 5, bits=40, sharp=9), rec("c", 10, bits=80, sharp=8)]
    run(rows)
    assert kept(rows) == {"a", "c"} and marker(rows[1])["anchor_id"] == "a"


def test_table_keep_one_only_near_identical():
    t = "table_coverage"
    rows = [rec("t1", 0, bits=0, gid="G", protected=t, sharp=10),
            rec("t2", 5, bits=30, gid="G", protected=t, sharp=9),        # pHash <= 48
            rec("t3", 10, bits=60, gid="G", protected="table_toast", sharp=8),  # same group, <= 64
            rec("t4", 15, bits=120, gid="G", protected=t, sharp=7),      # other table cluster
            rec("t5", 60, bits=0, protected=t, sharp=6),                 # beyond 30 s
            rec("t6", 20, bits=40, gid="H", protected=t, sharp=5)]       # pHash 40 still links
    summary = run(rows)
    assert kept(rows) == {"t1", "t4", "t5"}
    assert marker(rows[1]) == {"version": 2, "role": "reserve", "cause": "SIMILAR", "signal": "TABLE",
                               "anchor_id": "t1", "anchor_name": "t1.ARW"}
    assert marker(rows[0])["role"] == "table" and summary["reserved_table"] == 3
    assert summary["table_kept"] == 3


def test_free_photo_reserved_against_kept_table_and_manual():
    rows = [rec("m", 0, override=True, sharp=1), rec("f", 2, bits=10, sharp=99),
            rec("t", 30, protected="table_coverage", bits=100, sharp=1), rec("g", 31, bits=105, sharp=99)]
    run(rows)
    assert kept(rows) == {"m", "t"}
    assert marker(rows[1])["anchor_id"] == "m" and marker(rows[3])["anchor_id"] == "t"
    assert marker(rows[0])["role"] == "protected"


def test_ceiling_trims_densest_first():
    dense = [rec(f"d{i}", i * 10, bits=i * 60, sharp=10 - i) for i in range(4)]
    alone = [rec("i1", 500), rec("i2", 1000)]
    rows = dense + alone + rejects(4)
    summary = run(rows, target_max_percent=40)                  # 10 photos -> limit 4
    assert kept(rows) == {"d0", "d1", "i1", "i2"}
    assert marker(dense[3]) == {"version": 2, "role": "reserve", "cause": "CEILING", "signal": None,
                                "anchor_id": None, "anchor_name": None}
    assert summary["reserved_ceiling"] == 2 and summary["keep_after"] == 4
    assert summary["over_ceiling"] is False


def test_ceiling_spares_isolated_and_protected():
    rows = [rec("p", 0, override=True), rec("t", 5, protected="table_coverage", bits=100),
            rec("f", 10, bits=200), rec("i", 500), rec("u", None), *rejects(5)]
    summary = run(rows, target_max_percent=10)                  # 10 photos -> limit 1
    assert kept(rows) == {"p", "t", "i", "u"}
    assert marker(rows[2])["cause"] == "CEILING"
    assert summary["reserved_ceiling"] == 1 and summary["over_ceiling"] is True


def test_over_ceiling_and_below_min_flags():
    rows = [rec("a", 0), *rejects(9)]
    summary = run(rows, target_max_percent=30, target_min_percent=25)
    assert summary["below_min"] is True and summary["over_ceiling"] is False
    rows = [rec("a", 0), rec("b", 500, bits=100), *rejects(2)]
    summary = run(rows, target_max_percent=25, target_min_percent=10)   # limit 1, both isolated
    assert summary["over_ceiling"] is True and summary["below_min"] is False
    assert summary["keep_after"] == 2


def test_manual_keep_beats_v2_reserve():
    rows = [rec("a", 0, sharp=10), rec("b", 1, bits=10, sharp=9)]
    run(rows)
    assert final(rows[1]) == ("reject", kb.REASON)
    rows[1].decision.override = True
    assert final(rows[1])[0] == "keep"
    run(rows)                       # on re-filter the manual keep anchors its duplicate, as in v1
    assert marker(rows[1])["role"] == "protected" and kept(rows) == {"b"}
    assert marker(rows[0])["anchor_id"] == "b"


def test_v1_options_use_legacy_path():
    rows = [rec(x, i * 5, bits=i * 60, sharp=10 - i) for i, x in enumerate("abc")]
    summary = run(rows, V1)
    assert summary["version"] == 1 and kept(rows) == {"a", "b"}
    assert all(kb.KEY2 not in r.quality_evidence for r in rows)
    summary = run(rows)                                          # switching to v2 clears v1 markers
    assert summary["version"] == 2 and kept(rows) == {"a", "b", "c"}
    assert all(kb.KEY not in r.quality_evidence for r in rows)


def test_disabled_v2_clears_markers():
    rows = [rec("a", 0, sharp=10), rec("b", 1, bits=10, sharp=9)]
    run(rows)
    assert run(rows, enabled=False) is None
    assert kb.KEY2 not in rows[1].quality_evidence and final(rows[1])[0] == "keep"
    assert rows[1].quality_evidence["policy_result"]["final_action"] == "keep"


# --- Task 2: disposition and settings -------------------------------------------------------

def test_v2_reserve_disposition():
    r = rec("a", 0)
    r.quality_evidence[kb.KEY2] = {"version": 2, "role": "reserve", "cause": "SIMILAR"}
    assert final(r) == ("reject", kb.REASON)
    r.quality_evidence["merge_protected"] = True
    assert not kb.is_reserve(r.decision, r.quality_evidence)
    del r.quality_evidence["merge_protected"]
    r.quality_evidence["policy_result"]["profile"]["delivery_selector_version"] = 3
    assert final(r)[0] == "keep"


def test_validate_keep_budget_v1_and_v2_shapes():
    from otis_culling.domain.settings import (KEEP_BUDGET_DEFAULTS, KEEP_BUDGET_DEFAULTS_V2,
                                              SettingsValidationError, validate_keep_budget_options)
    assert KEEP_BUDGET_DEFAULTS_V2 == {"version": 2, "enabled": True, "target_max_percent": 30,
                                       "target_min_percent": 25}
    validate_keep_budget_options(KEEP_BUDGET_DEFAULTS)
    validate_keep_budget_options(KEEP_BUDGET_DEFAULTS_V2)
    for bad in ({"target_min_percent": 40}, {"target_max_percent": 4}, {"version": 4},  # v11.12: 3 is valid now
                {"enabled": 1}, {"per_series_cap": 2}):
        with pytest.raises(SettingsValidationError):
            validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V2, **bad))
    with pytest.raises(SettingsValidationError):
        validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS, version=2))


def _store():
    import sqlite3
    from otis_culling.otis_profiles import ProfileStore
    db = sqlite3.connect(":memory:")
    return db, ProfileStore(db, SimpleNamespace(), ui_less_review_default=True, enable_shoot_v4=True)


def test_factory_v2_migrates_targets_from_v1():
    import json
    from otis_culling.domain.settings import KEEP_BUDGET_DEFAULTS, validate_decision_policy
    from otis_culling.otis_profiles import FACTORY
    db, store = _store()
    old = dict(KEEP_BUDGET_DEFAULTS, target_max_percent=35, target_min_percent=20)
    db.execute("CREATE TABLE factory_keep_budget_v1 (slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
    db.execute("INSERT INTO factory_keep_budget_v1 VALUES(1,?)", (json.dumps(old),))
    snap = store.snapshot(FACTORY, "less_review")
    assert snap["keep_budget"] == {"version": 8, "enabled": True, "target_max_percent": 35,
                                   "target_min_percent": 20, "pose_cap": 1, "moment_scope": "series", "keep_orientations": True, "decor_layout": True, "fit_mode": "content", "fit_percent": 25, "fit_count": 300, "fit_absolute": False}   # v11.19 T1 (v7 in v11.17)
    validate_decision_policy(snap)
    stored = db.execute("SELECT payload FROM factory_keep_budget_v1").fetchone()[0]
    assert json.loads(stored) == old
    _, fresh = _store()
    assert fresh.snapshot(FACTORY, "less_review")["keep_budget"]["target_max_percent"] == 30


def test_factory_delivery_only_allows_keep_budget_v2():
    from otis_culling.otis_profiles import FACTORY, factory_delivery_only
    _, store = _store()
    snap = store.snapshot(FACTORY, "less_review")
    draft = dict(snap, keep_budget=dict(snap["keep_budget"], fit_mode="content", target_max_percent=40))
    assert factory_delivery_only(snap, draft)
    store.save_factory_delivery(draft, expected=snap)
    assert store.snapshot(FACTORY, "less_review")["keep_budget"]["target_max_percent"] == 40
    assert "keep_budget" not in store.snapshot(FACTORY, "automatic")


# --- Task 3: user-facing text ----------------------------------------------------------------

def test_budget_status_v2_flags():
    rows = [rec("a", 0), rec("b", 500, bits=100), rec("c", 501, bits=101), *rejects(1)]
    run(rows, target_max_percent=25, target_min_percent=10)      # limit 1; c reserved as duplicate
    assert kb.budget_status(rows) == "Ngân sách: Đạt 2/4 (50.0%) · Dự phòng 1 · vượt trần (còn ảnh không thể cắt)"
    rows = [rec("a", 0), *rejects(9)]
    run(rows, target_max_percent=30, target_min_percent=25)
    assert kb.budget_status(rows) == "Ngân sách: Đạt 1/10 (10.0%) · Dự phòng 0 · dưới mốc"


def test_detail_text_v2_similar_and_ceiling():
    from otis_culling.desktop.detail_decision import detail_summary
    rows = [rec("a", 0, sharp=10), rec("b", 1, bits=10, sharp=9)]
    run(rows)
    assert detail_summary(rows[1], None) == "Dự phòng · Trùng với a.ARW. Bấm Giữ để đưa về Đạt."
    rows = [rec("d0", 0), rec("d1", 10, bits=100, sharp=1), *rejects(2)]
    run(rows, target_max_percent=25)
    assert detail_summary(rows[1], None) == (
        "Dự phòng · Cắt theo trần đầu ra (đoạn nhiều ảnh Đạt). Bấm Giữ để đưa về Đạt.")
