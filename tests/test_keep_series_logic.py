"""Non-Qt tests for v11.15 series keep budget (plan 2026-12-09-otis-v11-15-series-dedupe)."""
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageDraw

from otis_culling.core import PhotoDecision, policy_disposition
from otis_culling.culling import keep_budget as kb
from otis_culling.culling import keep_series as ks
from otis_culling.domain.settings import (KEEP_BUDGET_DEFAULTS_V5, KEEP_BUDGET_DEFAULTS_V6, KEEP_BUDGET_DEFAULTS_V7, KEEP_BUDGET_DEFAULTS_V8, SettingsValidationError,
                                          validate_keep_budget_options)

PROFILE = {"id": "otis", "mode": "less_review", "policy_version": 1,
           "version": 1, "delivery_selector_version": 4}
V5 = {"version": 5, "enabled": True, "target_max_percent": 100, "target_min_percent": 1, "series_cap": 2}
V4 = {"version": 4, "enabled": True, "target_max_percent": 100, "target_min_percent": 1, "session_cap": 6}
BEIGE, WINE, RED, BLUE, WHITE = (225, 205, 175), (90, 15, 30), (200, 20, 30), (30, 60, 200), (245, 245, 245)
FACES = {1: [(0.42, 0.20, 0.12, 0.12)], 2: [(0.25, 0.20, 0.12, 0.12), (0.62, 0.20, 0.12, 0.12)]}


def png(background, clothes, faces):
    """450x300 frame: background colour, a skin face box and a torso colour under each face."""
    image = Image.new("RGB", (450, 300), background)
    draw = ImageDraw.Draw(image)
    for (x, y, w, h), colour in zip(faces, clothes):
        draw.rectangle([(x - 0.4 * w) * 450, (y + 1.1 * h) * 300, (x + 1.4 * w) * 450, 299], fill=colour)
        draw.rectangle([x * 450, y * 300, (x + w) * 450, (y + h) * 300], fill=(230, 180, 150))
    out = BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def rec(aid, t, *, people=1, background=BEIGE, clothes=(RED, RED), sharp=100.0, override=None,
        thumbnail=True, dino=None):
    faces = FACES.get(people, [])
    quality = {"policy_result": {"profile": dict(PROFILE), "action": "keep", "winning": "NO_ISSUE", "rules": []},
               "burst_v3": {},
               "delivery_roster_v9": {"kind": {0: "SCENE", 1: "SOLO", 2: "DUO"}[people],
                                      "faces": {f"face-{i}": list(b) for i, b in enumerate(faces)},
                                      "bodies": {}, "missing": []}}
    if dino is not None:
        quality["group_embedding"] = {"dino/test": dino}
    clock = {"version": 1, "seconds": 1_700_000_000.0 + t, "kind": "LOCAL"}
    asset = SimpleNamespace(asset_id=aid, path=Path(f"{aid}.JPG"), capture_clock=clock, width=6000, height=4000)
    return SimpleNamespace(asset=asset, status="OK", sharpness=sharp, phash=None, color_signature=None,
                           decision=PhotoDecision(asset_id=aid, override=override, auto_keep=True),
                           face_evidence={"face_observations": []}, quality_evidence=quality, diagnostics=[],
                           workflow_version=3,
                           thumbnail_png=png(background, clothes, faces) if thumbnail else b"")


def by_sharpness(members, _settings):
    return [r.asset.asset_id for r in sorted(members, key=lambda r: (-r.sharpness, r.asset.asset_id))]


def run(rows, options=None, identity=None, **over):
    s = SimpleNamespace(workflow_version=3, decision_policy=dict(PROFILE, keep_budget=dict(options or V5, **over)))
    return kb.apply_keep_budget(rows, s, rank=by_sharpness, identity=identity)


def mark(r):
    return r.quality_evidence[kb.KEY5]


def kept(rows):
    return [r.asset.asset_id for r in rows if policy_disposition(r.status, r.decision, r.quality_evidence)[0] == "keep"]


def rand_dino(seed):
    v = np.random.default_rng(seed).normal(size=64)
    return (v / np.linalg.norm(v)).tolist()


# --- Task 1: settings and factory ---------------------------------------------------------------

def test_validate_keep_budget_v5_shape():
    validate_keep_budget_options(KEEP_BUDGET_DEFAULTS_V5)
    assert KEEP_BUDGET_DEFAULTS_V5 == {"version": 5, "enabled": True, "target_max_percent": 30,
                                       "target_min_percent": 25, "series_cap": 2}
    for bad in (dict(KEEP_BUDGET_DEFAULTS_V5, session_cap=6), {k: v for k, v in KEEP_BUDGET_DEFAULTS_V5.items()
                                                               if k != "series_cap"},
                dict(KEEP_BUDGET_DEFAULTS_V5, version=6), dict(KEEP_BUDGET_DEFAULTS_V5, version=[5])):
        with pytest.raises(SettingsValidationError):
            validate_keep_budget_options(bad)


def test_series_cap_range():
    for good in (1, 5):
        validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V5, series_cap=good))
    for bad in (0, 6, 2.0, True):                                        # N5
        with pytest.raises(SettingsValidationError):
            validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V5, series_cap=bad))


def _store():
    import sqlite3
    from otis_culling.otis_profiles import ProfileStore
    db = sqlite3.connect(":memory:")
    return db, ProfileStore(db, SimpleNamespace(), ui_less_review_default=True, enable_shoot_v4=True)


def _table(db, name, payload):
    import json
    db.execute(f"CREATE TABLE {name} (slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
    db.execute(f"INSERT INTO {name} VALUES(1,?)", (json.dumps(payload),))


def test_factory_v5_seeds_from_v4():   # factory is v7 since v11.17 (PD-02)
    import json
    from otis_culling.domain.settings import validate_decision_policy
    from otis_culling.otis_profiles import FACTORY
    db, store = _store()
    v4 = {"version": 4, "enabled": False, "target_max_percent": 40, "target_min_percent": 20, "session_cap": 1}
    _table(db, "factory_keep_budget_v4", v4)
    snap = store.snapshot(FACTORY, "less_review")
    assert snap["keep_budget"] == dict(KEEP_BUDGET_DEFAULTS_V8, enabled=False, target_max_percent=40,
                                       target_min_percent=20)                  # session_cap not carried
    validate_decision_policy(snap)
    store.save_factory_delivery(dict(snap, keep_budget=dict(snap["keep_budget"], pose_cap=3)), expected=snap)
    assert store.snapshot(FACTORY, "less_review")["keep_budget"]["pose_cap"] == 3
    assert json.loads(db.execute("SELECT payload FROM factory_keep_budget_v4").fetchone()[0]) == v4   # N4
    snap = store.snapshot(FACTORY, "less_review")
    with pytest.raises(ValueError):
        store.save_factory_delivery(dict(snap, keep_budget=dict(v4)), expected=snap)
    _, store = _store()
    from otis_culling.domain.settings import KEEP_BUDGET_DEFAULTS_V9
    assert store.snapshot(FACTORY, "less_review")["keep_budget"] == KEEP_BUDGET_DEFAULTS_V9


# --- Task 2: series rules ---------------------------------------------------------------------

def test_same_moment_keeps_one():                                         # B1
    rows = [rec("a1", 0, sharp=50), rec("a2", 2, sharp=90)]
    summary = run(rows)
    assert kept(rows) == ["a2"]
    assert mark(rows[0])["cause"] == "MOMENT" and mark(rows[0])["anchor_name"] == "a2.JPG"
    assert summary["reserved_moment"] == 1 and summary["series"] == 1


def test_long_series_keeps_cap_plus_one():                                # B1
    rows = [rec(f"s{i:02d}", i * 8, sharp=100 - i, dino=rand_dino(i)) for i in range(40)]
    summary = run(rows)
    assert kept(rows) == ["s00", "s01", "s02"]                            # series_cap 2 + 1 (>= 25 photos)
    assert summary["series"] == 1 and summary["reserved_series"] == 37
    assert {mark(r)["series_id"] for r in rows} == {"ks-0001"}
    assert run(rows, series_cap=1)["keep_after"] == 2


def test_short_series_keeps_one():                                        # B1
    rows = [rec(f"q{i}", i * 5, sharp=100 - i) for i in range(4)]        # 15 s, no 4 s moment
    run(rows)
    assert kept(rows) == ["q0"]
    assert [mark(r)["cause"] for r in rows[1:]] == ["SERIES"] * 3


def test_medium_series_keeps_cap():
    rows = [rec(f"m{i}", i * 8, sharp=100 - i, dino=rand_dino(i)) for i in range(6)]
    run(rows)
    assert kept(rows) == ["m0", "m1"]


def test_clothing_change_splits():                                       # B2: another guest at the same backdrop
    a = [rec(f"a{i}", i * 8, people=2, clothes=(RED, WHITE), dino=rand_dino(i)) for i in range(3)]
    b = [rec(f"b{i}", 30 + i * 8, people=2, clothes=(RED, BLUE), dino=rand_dino(10 + i)) for i in range(3)]
    summary = run(a + b)
    assert summary["series"] == 2
    assert set(kept(a + b)) == {"a0", "a1", "b0", "b1"}


def test_background_change_splits():                                     # B2: altar vs backdrop
    rows = [rec("x1", 0, background=BEIGE), rec("x2", 30, background=WINE)]
    assert run(rows)["series"] == 2 and kept(rows) == ["x1", "x2"]


def test_headcount_change_splits():                                      # B2
    rows = [rec("h1", 0, people=1), rec("h2", 6, people=2)]
    assert run(rows)["series"] == 2 and kept(rows) == ["h1", "h2"]


def test_missing_cues_do_not_link_far_photos():                          # N3
    far = [rec("f1", 0, thumbnail=False), rec("f2", 60, thumbnail=False)]
    filler = [rec(f"g{i}", 30 + i, thumbnail=False) for i in range(5)]    # puts f1/f2 > 3 files apart
    for r in filler:
        r.decision.auto_keep = False
        r.quality_evidence["policy_result"]["action"] = "reject"
        r.quality_evidence["policy_result"]["winning"] = "EYES_CLOSED"
        r.quality_evidence["policy_result"]["rules"] = [{"code": "EYES_CLOSED", "applies": True, "sufficient": True,
                                                         "enabled": True, "action": "reject"}]
        r.asset.path = Path(f"f1x{r.asset.asset_id}.JPG")
    rows = far + filler
    summary = run(rows)
    assert summary["look_missing"] == 2 and summary["series"] == 2
    near = [rec("n1", 0, thumbnail=False), rec("n2", 10, thumbnail=False)]
    assert run(near)["series"] == 1


def test_manual_keep_never_reserved():                                    # N2
    rows = [rec("p1", 0, sharp=10, override=True), rec("p2", 1, sharp=90)]
    run(rows)
    assert mark(rows[0])["role"] == "protected" and kept(rows) == ["p1"]
    assert mark(rows[1])["cause"] == "MOMENT" and mark(rows[1])["anchor_name"] == "p1.JPG"


def test_v4_snapshot_keeps_v3_algorithm():                                # N1
    rows = [rec("o1", 0), rec("o2", 2)]
    summary = run(rows, V4)
    assert summary["version"] == 3
    assert all(kb.KEY3 in r.quality_evidence and kb.KEY5 not in r.quality_evidence for r in rows)


def test_rerun_clears_v5_markers():
    rows = [rec("c1", 0), rec("c2", 2)]
    run(rows)
    run(rows, V4)
    assert all(kb.KEY5 not in r.quality_evidence and kb.SUMMARY_KEY5 not in r.quality_evidence for r in rows)


def test_refilter_uses_preview_and_cached_identity(monkeypatch):          # N6
    import sqlite3
    from otis_culling.storage import v10_preview_store as store_mod
    from otis_culling.models import face_identity
    rows = [rec("r1", 0, sharp=90), rec("r2", 2, sharp=50)]
    pngs = {r.asset.asset_id: r.thumbnail_png for r in rows}
    for r in rows:
        r.thumbnail_png = b""
    db = sqlite3.connect(":memory:")
    monkeypatch.setattr(store_mod, "preview_key", lambda row: "k-" + row.asset.asset_id)
    store_mod.V10PreviewStore(db, create=True).put_many({"k-" + k: v for k, v in pngs.items()})
    seen = []

    class Recorder:
        def __init__(self, store, *, cached_only=False, should_cancel=None):
            seen.append(cached_only)

        def collect(self, row, *, requested_face_ids=None):
            return {}
    monkeypatch.setattr(face_identity, "IdentityRun", Recorder)
    before = db.execute("SELECT count(*), sum(bytes) FROM v10_preview_v1").fetchone()
    summary = run(rows, identity=SimpleNamespace(connection=db))
    assert summary["look_preview"] == 2 and summary["look_thumbnail"] == 0 and summary["look_missing"] == 0
    assert seen == [True] and summary["identity_frames"] == 2
    assert db.execute("SELECT count(*), sum(bytes) FROM v10_preview_v1").fetchone() == before
    assert kept(rows) == ["r1"]


def test_identity_vetoes_different_person():
    rows = [rec("i1", 0), rec("i2", 2)]
    looks = {id(r): ks.look_from_rgb(r, np.asarray(Image.open(BytesIO(r.thumbnail_png)).convert("RGB")))
             for r in rows}
    e1, e2 = np.eye(128, dtype=np.float32)[:1], np.eye(128, dtype=np.float32)[1:2]
    cues = ks.Cues(rows, looks, {id(rows[0]): e1, id(rows[1]): e2})
    assert not ks.same_series(cues, rows[0], rows[1])
    assert ks.same_series(ks.Cues(rows, looks, {id(rows[0]): e1, id(rows[1]): e1}), rows[0], rows[1])


def test_look_masks_people_from_background():
    row = rec("l1", 0, background=BEIGE, clothes=(BLUE,))
    look = ks.look_from_rgb(row, np.asarray(Image.open(BytesIO(row.thumbnail_png)).convert("RGB")))
    other = rec("l2", 0, background=BEIGE, clothes=(RED,))
    look2 = ks.look_from_rgb(other, np.asarray(Image.open(BytesIO(other.thumbnail_png)).convert("RGB")))
    assert float(np.minimum(look.background, look2.background).sum()) > 0.9      # torso colour masked out
    assert look.people.shape == (1, ks.BINS)
    assert float(np.minimum(look.people[0], look2.people[0]).sum()) < 0.2


# --- Task 3/4: summary, disposition and text ----------------------------------------------------

def test_summary_keys_and_warning_only_ceiling():
    rows = [rec(f"w{i}", i * 300) for i in range(6)]                   # > 240 s apart: six series
    summary = run(rows, target_max_percent=5, target_min_percent=1)
    for key in ("candidates", "protected", "table_kept", "reserved_table", "series", "multi_series",
                "largest_series", "reserved_moment", "reserved_series", "look_thumbnail", "look_preview",
                "look_missing", "identity_frames", "identity_cache_hits", "identity_missing", "series_cap",
                "keep_before", "keep_after", "denominator", "target_min", "target_max", "over_ceiling",
                "below_min", "look_ms", "series_ms", "elapsed_ms"):
        assert key in summary, key
    assert summary["keep_after"] == 6 and summary["over_ceiling"] is True    # PD-06: warns, never trims
    assert "vượt trần (cảnh báo)" in kb.budget_status(rows)


def test_reserve_disposition_and_detail_text():
    from otis_culling.desktop.detail_decision import detail_summary
    moment = [rec("d1", 0, sharp=90), rec("d2", 2, sharp=10)]
    run(moment)
    assert policy_disposition(moment[1].status, moment[1].decision, moment[1].quality_evidence) == (
        "reject", "KEEP_BUDGET_RESERVE")
    assert detail_summary(moment[1], None) == "Dự phòng · Cùng khoảnh khắc với d1.JPG. Bấm Giữ để đưa về Đạt."
    series = [rec(f"e{i}", i * 5, sharp=100 - i) for i in range(4)]
    run(series)
    assert detail_summary(series[2], None) == (
        "Dự phòng · Cùng người, cùng cảnh với e0.JPG; series này đã đủ ảnh. Bấm Giữ để đưa về Đạt.")


def test_editor_text_v5():
    from otis_culling.desktop.profile_editor import keep_budget_lines
    lines = keep_budget_lines(KEEP_BUDGET_DEFAULTS_V5)
    assert "Tối đa Đạt mỗi series: 2 ảnh" in lines
    assert "Trần đầu ra (cảnh báo): 30%" in lines
    assert not any("phiên tạo dáng" in x for x in lines)
    assert "Trần đầu ra: 30%" in keep_budget_lines(dict(V4, target_max_percent=30))
