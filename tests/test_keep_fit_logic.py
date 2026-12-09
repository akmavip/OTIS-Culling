"""Non-Qt tests for v11.19 T1: keep budget v8 hard fit (plan 2026-12-09-otis-v11-19-fit-and-modes)."""
import json
from types import SimpleNamespace

import pytest

from otis_culling.culling import keep_budget as kb
from otis_culling.culling import keep_series as ks
from otis_culling.domain.settings import (KEEP_BUDGET_DEFAULTS_V7, KEEP_BUDGET_DEFAULTS_V8,
                                          SettingsValidationError, validate_keep_budget_options)
from tests.test_keep_pose_logic import FakeEncoder, _store, by_sharpness, kept, rec, settings


@pytest.fixture(autouse=True)
def fake_encoder(monkeypatch):
    monkeypatch.setattr(ks, "SubjectEncoder", FakeEncoder)


def row(aid, role, series, *, cause=None, signal=None, sharp=50, warn=0):
    rules = [{"applies": True, "action": "review", "code": "X"}] * warn
    quality = {"policy_result": {"rules": rules},
               kb.KEY6: dict(version=8, role=role, cause=cause, signal=signal, anchor_id=None,
                             anchor_name=None, series_id=series, pose_id=None)}
    return SimpleNamespace(asset=SimpleNamespace(asset_id=aid), sharpness=sharp, quality_evidence=quality)


def ranked(rows):
    return sorted(rows, key=lambda r: (-r.sharpness, r.asset.asset_id))


def mark(role, cause=None, signal=None, anchor=None, series_id=None, pose_id=None):
    m = kb._marker2(role, cause, signal, anchor, version=8)
    m.update(series_id=series_id, pose_id=pose_id)
    return m


def fit(rows, mode="count", target=0, absolute=False, total=100):
    options = dict(KEEP_BUDGET_DEFAULTS_V8, fit_mode=mode, fit_count=max(1, target), fit_percent=max(5, target),
                   fit_absolute=absolute)
    return kb._fit(rows, options, total, ranked, mark)


def roles(rows):
    return {r.asset.asset_id: r.quality_evidence[kb.KEY6]["role"] for r in rows}


def keeps(rows):
    return sorted(r.asset.asset_id for r in rows if r.quality_evidence[kb.KEY6]["role"] != "reserve")


def test_v8_shape_and_ranges():
    validate_keep_budget_options(KEEP_BUDGET_DEFAULTS_V8)
    assert KEEP_BUDGET_DEFAULTS_V8 == dict(KEEP_BUDGET_DEFAULTS_V7, version=8, fit_mode="content", fit_percent=25,
                                           fit_count=300, fit_absolute=False)
    for bad in ({"fit_mode": "x"}, {"fit_percent": 4}, {"fit_count": 0}, {"fit_absolute": 1}, {"fit_mode": 1}):
        with pytest.raises(SettingsValidationError):
            validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V8, **bad))
    with pytest.raises(SettingsValidationError):
        validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V7, fit_mode="content"))


def test_add_order_pose_then_representative_then_moment():
    rows = [row("k1", "keep", "s1"), row("m1", "reserve", "s1", cause="MOMENT", sharp=99),
            row("r1", "reserve", "s1", cause="SIMILAR", signal="REPRESENTATIVE", sharp=90),
            row("p1", "reserve", "s1", cause="POSE", sharp=10)]
    out = fit(rows, target=2)
    assert keeps(rows) == ["k1", "p1"] and out["fit_added"] == {"POSE": 1}
    fit(rows, target=3)
    assert keeps(rows) == ["k1", "p1", "r1"]
    out = fit(rows, target=10)
    assert keeps(rows) == ["k1", "m1", "p1", "r1"] and out["fit_short"] == 6
    added = rows[1].quality_evidence[kb.KEY6]
    assert added["role"] == "keep" and added["cause"] == "FIT" and added["series_id"] == "s1"


def test_add_spreads_across_series_and_prefers_clean_best():
    rows = [row("a", "keep", "s1"), row("b", "keep", "s1"), row("c", "keep", "s2"),
            row("a2", "reserve", "s1", cause="POSE", sharp=99),
            row("c2", "reserve", "s2", cause="POSE", sharp=20, warn=1),
            row("c3", "reserve", "s2", cause="POSE", sharp=10)]
    fit(rows, target=4)
    assert keeps(rows) == ["a", "b", "c", "c3"]   # s2 has fewer Đạt; clean c3 before warned c2


def test_add_never_touches_defects_or_manual():
    rows = [row("k", "keep", "s1"), row("x", "reserve", "s1", cause="SIMILAR", signal="OTHER")]
    rows.append(SimpleNamespace(asset=SimpleNamespace(asset_id="hard"), sharpness=1,
                                quality_evidence={kb.KEY6: dict(role="protected", series_id="s1")}))
    out = fit(rows, target=5)
    assert keeps(rows) == ["hard", "k"] and out["fit_short"] == 3


def test_drop_biggest_series_first_warned_and_low_first():
    rows = [row("a1", "keep", "s1", sharp=90), row("a2", "keep", "s1", sharp=80, warn=1),
            row("a3", "keep", "s1", sharp=10), row("b1", "keep", "s2", sharp=90), row("b2", "keep", "s2", sharp=5),
            row("c1", "keep", "s3", sharp=1)]
    out = fit(rows, target=5)
    assert keeps(rows) == ["a1", "a3", "b1", "b2", "c1"]       # s1 (3 Đạt) loses its warned photo first
    out = fit(rows, target=3)
    assert keeps(rows) == ["a1", "b1", "c1"] and out["fit_removed"] == {"SERIES": 2}
    dropped = rows[4].quality_evidence[kb.KEY6]
    assert dropped["role"] == "reserve" and dropped["cause"] == "FIT" and dropped["signal"] == "OVER"


def test_drop_keeps_one_per_series_unless_absolute():
    def make():
        return [row("a1", "keep", "s1", sharp=90), row("a2", "keep", "s1", sharp=50), row("b1", "keep", "s2", sharp=30),
                row("c1", "keep", "s3", sharp=20, warn=1), row("hard", "protected", "s4")]
    rows = make()
    out = fit(rows, target=2)
    assert keeps(rows) == ["a1", "b1", "c1", "hard"] and out["fit_over"] == 2 and out["fit_unique_removed"] == 0
    rows = make()
    out = fit(rows, target=2, absolute=True)
    assert keeps(rows) == ["a1", "hard"] and out["fit_unique_removed"] == 2 and out["fit_over"] == 0


def test_drop_table_kept_last_in_tier():
    rows = [row("t1", "table", "s1", sharp=1), row("k1", "keep", "s1", sharp=99), row("k2", "keep", "s1", sharp=98)]
    fit(rows, target=2)
    assert keeps(rows) == ["k1", "t1"]


def test_percent_target_and_reserve_detection():
    rows = [row(f"k{i}", "keep", f"s{i}") for i in range(10)]
    out = fit(rows, mode="percent", target=5, total=100, absolute=True)
    assert out["fit_target"] == 5 and len(keeps(rows)) == 5
    decision = SimpleNamespace(override=None)
    assert kb.is_reserve(decision, rows[-1].quality_evidence) or kb.is_reserve(decision, rows[0].quality_evidence)


# --- through apply_keep_budget ---------------------------------------------------------------------

V8 = dict(KEEP_BUDGET_DEFAULTS_V8, target_max_percent=100, target_min_percent=1)
V7 = dict(KEEP_BUDGET_DEFAULTS_V7, target_max_percent=100, target_min_percent=1)


def album():
    # One series, one pose: the later frames become reserves (MOMENT / POSE).
    return [rec(f"p{i}", i * 2, sharp=100 - i) for i in range(6)]


def test_content_mode_equals_v7():
    a, b = album(), album()
    kb.apply_keep_budget(a, settings(V7), rank=by_sharpness)
    summary = kb.apply_keep_budget(b, settings(V8), rank=by_sharpness)
    assert kept(a) == kept(b) and summary["version"] == 8 and summary["fit_mode"] == "content"
    assert summary["over_ceiling"] is False and summary["below_min"] is False and "fit_target" not in summary


def test_fit_count_through_budget_and_status():
    rows = album()
    base = kb.apply_keep_budget(rows, settings(V8), rank=by_sharpness)["keep_after"]
    assert base < 4
    summary = kb.apply_keep_budget(rows, settings(V8, fit_mode="count", fit_count=4), rank=by_sharpness)
    assert len(kept(rows)) == 4 and summary["keep_after"] == 4 and summary["limit"] == 4
    assert summary["fit_target"] == 4 and summary["over_ceiling"] is False and summary["below_min"] is False
    rows[5].decision.override = False                  # manual Bỏ is never pulled back
    summary = kb.apply_keep_budget(rows, settings(V8, fit_mode="count", fit_count=50), rank=by_sharpness)
    assert summary["fit_target"] == 6                     # capped at the album size
    assert kept(rows) == ["p0", "p1", "p2", "p3", "p4"] and summary["fit_short"] == 1 and summary["below_min"] is True
    assert "thiếu 1 so với mục tiêu 6" in kb.budget_status(rows)


def test_factory_v8_seeds_from_v7_keeping_choices():
    from otis_culling.domain.settings import validate_decision_policy
    from otis_culling.otis_profiles import FACTORY
    db, store = _store()
    v7 = dict(KEEP_BUDGET_DEFAULTS_V7, pose_cap=2, moment_scope="pose", keep_orientations=False, decor_layout=False,
              target_max_percent=40, target_min_percent=20)
    db.execute("CREATE TABLE factory_keep_budget_v7 (slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
    db.execute("INSERT INTO factory_keep_budget_v7 VALUES(1,?)", (json.dumps(v7),))
    snap = store.snapshot(FACTORY, "less_review")
    assert snap["keep_budget"] == dict(v7, version=8, fit_mode="content", fit_percent=25, fit_count=300,
                                       fit_absolute=False)
    validate_decision_policy(snap)
    store.save_factory_delivery(dict(snap, keep_budget=dict(snap["keep_budget"], fit_mode="percent")), expected=snap)
    assert store.snapshot(FACTORY, "less_review")["keep_budget"]["fit_mode"] == "percent"
    assert json.loads(db.execute("SELECT payload FROM factory_keep_budget_v7").fetchone()[0]) == v7


def test_keep_budget_lines_v8_and_detail_text():
    from otis_culling.desktop.profile_editor import keep_budget_lines
    lines = keep_budget_lines(KEEP_BUDGET_DEFAULTS_V8)
    assert "Số ảnh Đạt: Theo nội dung (không thêm/bớt)" in lines
    assert not any("Trần" in x or "Mốc" in x for x in lines)
    lines = keep_budget_lines(dict(KEEP_BUDGET_DEFAULTS_V8, fit_mode="percent", fit_percent=27))
    assert "Mục tiêu Đạt (% tổng ảnh): 27%" in lines and "Fit tuyệt đối: Tắt" in lines
    assert "Trần đầu ra (cảnh báo): 30%" in keep_budget_lines(KEEP_BUDGET_DEFAULTS_V7)
