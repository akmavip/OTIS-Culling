"""Non-Qt tests for v11.17 decor layout groups (plan 2026-12-09-otis-v11-17-decor-layout)."""
import json
from math import sqrt
from types import SimpleNamespace

import numpy as np
import pytest

from otis_culling.culling import keep_budget as kb
from otis_culling.culling import keep_series as ks
from otis_culling.domain.settings import (KEEP_BUDGET_DEFAULTS_V6, KEEP_BUDGET_DEFAULTS_V7, KEEP_BUDGET_DEFAULTS_V8,
                                          SettingsValidationError, validate_keep_budget_options)
from tests.test_keep_pose_logic import _store, by_sharpness, kept, mark, rec, settings

V7 = dict(KEEP_BUDGET_DEFAULTS_V7, target_max_percent=100, target_min_percent=1)
V6 = dict(KEEP_BUDGET_DEFAULTS_V6, target_max_percent=100, target_min_percent=1)


def unit(cos):
    return [cos, sqrt(max(0.0, 1 - cos * cos))]


class FakeEncoder:
    def __init__(self, pixels, should_cancel=None):
        from collections import Counter
        self.stats = Counter()

    def vector(self, row):
        return None if row.vec is None else np.asarray(row.vec, np.float32) / np.linalg.norm(row.vec)

    def layout(self, row):
        lay = getattr(row, "lay", None)
        self.stats["layout_encoded" if lay is not None else "layout_missing"] += 1
        return None if lay is None else np.asarray(lay, np.float32) / np.linalg.norm(lay)


@pytest.fixture(autouse=True)
def fake_encoder(monkeypatch):
    monkeypatch.setattr(ks, "SubjectEncoder", FakeEncoder)


def decor(aid, t, lay, sharp, **kw):
    row = rec(aid, t, people=0, sharp=sharp, **kw)
    row.lay = lay
    return row


def run(rows, options=None, **over):
    return kb.apply_keep_budget(rows, settings(options or V7, **over), rank=by_sharpness)


def test_v7_shape_and_ranges():
    validate_keep_budget_options(KEEP_BUDGET_DEFAULTS_V7)
    validate_keep_budget_options(KEEP_BUDGET_DEFAULTS_V6)
    assert KEEP_BUDGET_DEFAULTS_V7 == dict(KEEP_BUDGET_DEFAULTS_V6, version=7, decor_layout=True)
    validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V7, decor_layout=False))
    for bad in ({"decor_layout": 1}, {"pose_cap": 4}, {"moment_scope": "x"}):
        with pytest.raises(SettingsValidationError):
            validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V7, **bad))
    with pytest.raises(SettingsValidationError):
        validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V6, decor_layout=True))


def test_factory_v7_seeds_from_v6_keeping_choices():                           # N4
    from otis_culling.domain.settings import validate_decision_policy
    from otis_culling.otis_profiles import FACTORY
    db, store = _store()
    v6 = dict(KEEP_BUDGET_DEFAULTS_V6, enabled=False, target_max_percent=40, target_min_percent=20, pose_cap=2,
              moment_scope="pose", keep_orientations=False)
    db.execute("CREATE TABLE factory_keep_budget_v6 (slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
    db.execute("INSERT INTO factory_keep_budget_v6 VALUES(1,?)", (json.dumps(v6),))
    snap = store.snapshot(FACTORY, "less_review")
    assert snap["keep_budget"] == dict(v6, version=8, decor_layout=True, fit_mode="content", fit_percent=25, fit_count=300, fit_absolute=False)   # v11.19: factory v8
    validate_decision_policy(snap)
    store.save_factory_delivery(dict(snap, keep_budget=dict(snap["keep_budget"], decor_layout=False)), expected=snap)
    assert store.snapshot(FACTORY, "less_review")["keep_budget"]["decor_layout"] is False
    assert json.loads(db.execute("SELECT payload FROM factory_keep_budget_v6").fetchone()[0]) == v6
    snap = store.snapshot(FACTORY, "less_review")
    with pytest.raises(ValueError):
        store.save_factory_delivery(dict(snap, keep_budget=dict(v6)), expected=snap)
    _, store = _store()
    from otis_culling.domain.settings import KEEP_BUDGET_DEFAULTS_V9
    assert store.snapshot(FACTORY, "less_review")["keep_budget"] == KEEP_BUDGET_DEFAULTS_V9


def test_keep_budget_lines_v7():
    from otis_culling.desktop.profile_editor import keep_budget_lines
    lines = keep_budget_lines(KEEP_BUDGET_DEFAULTS_V7)
    assert "Tách ảnh decor theo bố cục: Bật" in lines
    assert "Số ảnh giữ mỗi tư thế: 1 ảnh" in lines and "Trần đầu ra (cảnh báo): 30%" in lines
    assert not any("decor" in x for x in keep_budget_lines(KEEP_BUDGET_DEFAULTS_V6))


def test_decor_split_by_layout():                                               # B1
    rows = [decor("d1", 0, [1, 0], 90), decor("d2", 15, unit(0.9), 80), decor("d3", 30, unit(0.3), 70)]
    summary = run(rows)
    assert kept(rows) == ["d1", "d3"] and mark(rows[1])["cause"] == "POSE"
    assert summary["version"] == 7 and summary["decor_layout"] is True
    assert summary["layout_encoded"] > 0 and mark(rows[0])["version"] == 7
    run(rows, decor_layout=False)
    assert kept(rows) == ["d1"]


def test_decor_threshold_and_anchor():                                          # B2
    rows = [decor("a1", 0, [1, 0], 90), decor("a2", 15, unit(0.77), 80)]
    run(rows)
    assert kept(rows) == ["a1", "a2"]
    rows = [decor("b1", 0, [1, 0], 90), decor("b2", 15, unit(0.82), 80)]
    run(rows)
    assert kept(rows) == ["b1"]


def test_v6_snapshot_keeps_v6_decor():                                          # N1
    rows = [decor("e1", 0, [1, 0], 90), decor("e2", 15, unit(0.3), 80)]
    summary = run(rows, V6)
    assert kept(rows) == ["e1"] and summary["version"] == 6 and "decor_layout" not in summary
    assert mark(rows[0])["version"] == 6


def test_people_groups_unchanged():                                             # N2
    def rows():
        return [rec("p1", 0, vec=[1, 0], sharp=90), rec("p2", 10, vec=unit(0.9), sharp=80),
                rec("p3", 20, vec=unit(0.4), sharp=70), rec("p4", 30, face_h=0.2, sharp=60)]
    a, b = rows(), rows()
    run(a, V6)
    run(b)
    assert kept(a) == kept(b) == ["p1", "p3", "p4"]
    assert [mark(r)["pose_id"] for r in a] == [mark(r)["pose_id"] for r in b]


def test_decor_layout_missing_abstains():                                       # N3
    rows = [decor("m1", 0, None, 90), decor("m2", 15, None, 80)]
    summary = run(rows)
    assert kept(rows) == ["m1"] and summary["layout_missing"] > 0


def test_real_encoder_layout_missing_model(monkeypatch):                       # N3 (real encoder)
    monkeypatch.undo()
    monkeypatch.setattr(ks, "_open_dino", lambda: (_ for _ in ()).throw(RuntimeError("MODEL_UNAVAILABLE")))
    rows = [rec("r1", 0, people=0, sharp=90), rec("r2", 15, people=0, sharp=80)]
    summary = run(rows)
    assert kept(rows) == ["r1"] and summary["layout_missing"] == 2 and summary["layout_encoded"] == 0
