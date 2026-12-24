"""Non-Qt tests for v11.16 pose groups + representative check (plan 2026-12-09-otis-v11-16-pose-dedupe)."""
import json
from io import BytesIO
from math import sqrt
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageDraw

from otis_culling.core import PhotoDecision, policy_disposition
from otis_culling.culling import keep_budget as kb
from otis_culling.culling import keep_series as ks
from otis_culling.domain.settings import (KEEP_BUDGET_DEFAULTS_V5, KEEP_BUDGET_DEFAULTS_V6, KEEP_BUDGET_DEFAULTS_V7, KEEP_BUDGET_DEFAULTS_V8,
                                          SettingsValidationError, validate_keep_budget_options)

PROFILE = {"id": "otis", "mode": "less_review", "policy_version": 1,
           "version": 1, "delivery_selector_version": 4}
V6 = dict(KEEP_BUDGET_DEFAULTS_V6, target_max_percent=100, target_min_percent=1)
V5 = {"version": 5, "enabled": True, "target_max_percent": 100, "target_min_percent": 1, "series_cap": 2}
BEIGE, RED = (225, 205, 175), (200, 20, 30)


def png(faces, size=(450, 300)):
    W, H = size
    image = Image.new("RGB", size, BEIGE)
    draw = ImageDraw.Draw(image)
    for x, y, w, h in faces:
        draw.rectangle([(x - 0.4 * w) * W, (y + 1.1 * h) * H, (x + 1.4 * w) * W, H - 1], fill=RED)
        draw.rectangle([x * W, y * H, (x + w) * W, (y + h) * H], fill=(230, 180, 150))
    out = BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def rec(aid, t, *, people=1, face_h=0.12, portrait=False, sharp=100.0, override=None, thumbnail=True,
        dino=None, vec=None, path=None):
    faces = [(0.42, 0.20, face_h * 0.8, face_h)] if people == 1 else [
        (0.20 + 0.25 * i, 0.20, face_h * 0.8, face_h) for i in range(people)]
    quality = {"policy_result": {"profile": dict(PROFILE), "action": "keep", "winning": "NO_ISSUE", "rules": []},
               "burst_v3": {},
               "delivery_roster_v9": {"kind": {0: "SCENE", 1: "SOLO"}.get(people, "GROUP"),
                                      "faces": {f"face-{i}": list(b) for i, b in enumerate(faces)},
                                      "bodies": {}, "missing": []}}
    if dino is not None:
        quality["group_embedding"] = {"dino/test": dino}
    clock = {"version": 1, "seconds": 1_700_000_000.0 + t, "kind": "LOCAL"}
    W, H = (4000, 6000) if portrait else (6000, 4000)
    asset = SimpleNamespace(asset_id=aid, path=Path(path or f"{aid}.JPG"), capture_clock=clock, width=W, height=H)
    row = SimpleNamespace(asset=asset, status="OK", sharpness=sharp, phash=None, color_signature=None,
                          decision=PhotoDecision(asset_id=aid, override=override, auto_keep=True),
                          face_evidence={"face_observations": []}, quality_evidence=quality, diagnostics=[],
                          workflow_version=3,
                          thumbnail_png=png(faces, (300, 450) if portrait else (450, 300)) if thumbnail else b"")
    row.vec = vec
    return row


class FakeEncoder:
    def __init__(self, pixels, should_cancel=None):
        from collections import Counter
        self.stats = Counter()

    def vector(self, row):
        if row.vec is None:
            return None
        v = np.asarray(row.vec, np.float32)
        return v / np.linalg.norm(v)


@pytest.fixture(autouse=True)
def fake_encoder(monkeypatch):
    monkeypatch.setattr(ks, "SubjectEncoder", FakeEncoder)


def by_sharpness(members, _settings):
    return [r.asset.asset_id for r in sorted(members, key=lambda r: (-r.sharpness, r.asset.asset_id))]


def settings(options=None, **over):
    return SimpleNamespace(workflow_version=3, decision_policy=dict(PROFILE, keep_budget=dict(options or V6, **over)))


def run(rows, options=None, identity=None, **over):
    return kb.apply_keep_budget(rows, settings(options, **over), rank=by_sharpness, identity=identity)


def kept(rows):
    return [r.asset.asset_id for r in rows if policy_disposition(r.status, r.decision, r.quality_evidence)[0] == "keep"]


def mark(r):
    return r.quality_evidence[kb.KEY6]


DINO = (np.ones(64) / 8).tolist()


# --- Task 1: settings, factory, texts --------------------------------------------------------------

def test_v6_shape_and_ranges():
    validate_keep_budget_options(KEEP_BUDGET_DEFAULTS_V6)
    validate_keep_budget_options(KEEP_BUDGET_DEFAULTS_V5)
    assert KEEP_BUDGET_DEFAULTS_V6 == {"version": 6, "enabled": True, "target_max_percent": 30,
                                       "target_min_percent": 25, "pose_cap": 1, "moment_scope": "series",
                                       "keep_orientations": True}
    for good in ({"pose_cap": 3}, {"moment_scope": "pose"}, {"keep_orientations": False}):
        validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V6, **good))
    for bad in ({"pose_cap": 0}, {"pose_cap": 4}, {"moment_scope": "x"}, {"moment_scope": 1},
                {"keep_orientations": 1}, {"series_cap": 2}):
        with pytest.raises(SettingsValidationError):
            validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V6, **bad))


def _store():
    import sqlite3
    from otis_culling.otis_profiles import ProfileStore
    db = sqlite3.connect(":memory:")
    return db, ProfileStore(db, SimpleNamespace(), ui_less_review_default=True, enable_shoot_v4=True)


def test_factory_v6_seeds_from_v5_once():   # factory is v7 since v11.17 (PD-02)
    from otis_culling.domain.settings import validate_decision_policy
    from otis_culling.otis_profiles import FACTORY
    db, store = _store()
    v5 = {"version": 5, "enabled": False, "target_max_percent": 40, "target_min_percent": 20, "series_cap": 4}
    db.execute("CREATE TABLE factory_keep_budget_v5 (slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
    db.execute("INSERT INTO factory_keep_budget_v5 VALUES(1,?)", (json.dumps(v5),))
    snap = store.snapshot(FACTORY, "less_review")
    assert snap["keep_budget"] == dict(KEEP_BUDGET_DEFAULTS_V8, enabled=False, target_max_percent=40,
                                       target_min_percent=20)
    validate_decision_policy(snap)
    store.save_factory_delivery(dict(snap, keep_budget=dict(snap["keep_budget"], pose_cap=2,
                                                            moment_scope="pose")), expected=snap)
    assert store.snapshot(FACTORY, "less_review")["keep_budget"]["moment_scope"] == "pose"
    assert json.loads(db.execute("SELECT payload FROM factory_keep_budget_v5").fetchone()[0]) == v5
    snap = store.snapshot(FACTORY, "less_review")
    with pytest.raises(ValueError):
        store.save_factory_delivery(dict(snap, keep_budget=dict(v5)), expected=snap)
    _, store = _store()
    from otis_culling.domain.settings import KEEP_BUDGET_DEFAULTS_V9
    assert store.snapshot(FACTORY, "less_review")["keep_budget"] == KEEP_BUDGET_DEFAULTS_V9


def test_v6_detail_text_pose():
    from otis_culling.desktop.detail_decision import detail_summary
    rows = [rec("p1", 0, sharp=90), rec("p2", 10, sharp=10)]
    run(rows)
    assert mark(rows[1])["cause"] == "POSE"
    assert policy_disposition(rows[1].status, rows[1].decision, rows[1].quality_evidence) == (
        "reject", "KEEP_BUDGET_RESERVE")
    assert detail_summary(rows[1], None) == (
        "Dự phòng · Cùng tư thế, cùng khung hình với p1.JPG. Bấm Giữ để đưa về Đạt.")


def test_keep_budget_lines_v6():
    from otis_culling.desktop.profile_editor import keep_budget_lines
    lines = keep_budget_lines(KEEP_BUDGET_DEFAULTS_V6)
    assert "Số ảnh giữ mỗi tư thế: 1 ảnh" in lines
    assert "Phạm vi cùng khoảnh khắc: Cả series" in lines
    assert "Giữ cả ảnh ngang và dọc: Bật" in lines
    assert "Trần đầu ra (cảnh báo): 30%" in lines
    assert not any("series:" in x for x in lines)
    assert "Tối đa Đạt mỗi series: 2 ảnh" in keep_budget_lines(KEEP_BUDGET_DEFAULTS_V5)


# --- Task 2: pose groups and selection -------------------------------------------------------------

def test_pose_split_by_zoom():                                                  # B1
    rows = [rec("z1", 0, face_h=0.12, sharp=90), rec("z2", 10, face_h=0.18, sharp=80)]
    run(rows)
    assert kept(rows) == ["z1", "z2"]
    rows = [rec("y1", 0, face_h=0.12, sharp=90), rec("y2", 10, face_h=0.156, sharp=80)]
    run(rows)
    assert kept(rows) == ["y1"]


def test_pose_split_by_subject():                                               # B2
    rows = [rec("s1", 0, vec=[1, 0], sharp=90), rec("s2", 10, vec=[0.4, sqrt(1 - 0.16)], sharp=80)]
    run(rows)
    assert kept(rows) == ["s1", "s2"]
    rows = [rec("t1", 0, vec=[1, 0], sharp=90), rec("t2", 10, vec=[0.9, sqrt(1 - 0.81)], sharp=80)]
    run(rows)
    assert kept(rows) == ["t1"]


def test_orientation_setting():                                                 # B3
    rows = [rec("o1", 0, face_h=0.12, sharp=90), rec("o2", 10, face_h=0.08, portrait=True, sharp=80)]
    run(rows)
    assert kept(rows) == ["o1", "o2"]
    run(rows, keep_orientations=False)
    assert kept(rows) == ["o1"]


def test_moment_scope():                                                        # N5
    rows = [rec("m1", 0, face_h=0.12, sharp=90), rec("m2", 2, face_h=0.24, sharp=80)]
    run(rows)
    assert kept(rows) == ["m1"] and mark(rows[1])["cause"] == "MOMENT"
    run(rows, moment_scope="pose")
    assert kept(rows) == ["m1", "m2"]


def test_representative_check_headcount_flicker():                              # B4
    x1 = rec("x1", 0, people=2, dino=DINO, sharp=50)
    y1 = rec("y1", 1, people=1, dino=DINO, sharp=90)
    rows = [x1, y1]
    summary = run(rows)
    assert kept(rows) == ["y1"]
    assert mark(x1)["cause"] == "SIMILAR" and mark(x1)["signal"] == "REPRESENTATIVE"
    assert mark(x1)["anchor_name"] == "y1.JPG"
    assert summary["version"] == 6 and summary["rep_reserved"] == 1 and summary["rep_swapped"] == 0
    for key in ("pose_groups", "reserved_pose", "reserved_moment", "look_source", "subject_missing",
                "subject_ms", "rep_ms", "moment_scope", "keep_orientations", "pose_cap"):
        assert key in summary
    other = (-np.ones(64) / 8).tolist()
    x1 = rec("x1", 0, people=2, dino=DINO, sharp=95)
    y1 = rec("y1", 1, people=1, dino=DINO, sharp=90)
    y2 = rec("y2", 12, people=1, dino=other, sharp=80)
    rows = [x1, y1, y2]
    summary = run(rows)
    assert kept(rows) == ["x1", "y2"] and summary["rep_swapped"] == 1


def test_representative_never_drops_protected():                               # N2
    x1 = rec("x1", 0, people=2, dino=DINO, sharp=10, override=True)
    y1 = rec("y1", 1, people=1, dino=DINO, sharp=90)
    rows = [x1, y1]
    run(rows)
    assert kept(rows) == ["x1"]


def test_encoder_missing_abstains(monkeypatch):                                # N3
    monkeypatch.undo()
    monkeypatch.setattr(ks, "_open_dino", lambda: (_ for _ in ()).throw(RuntimeError("MODEL_UNAVAILABLE")))
    rows = [rec("n1", 0, sharp=90), rec("n2", 10, sharp=80), rec("n3", 20, face_h=0.2, sharp=70)]
    summary = run(rows)
    assert kept(rows) == ["n1", "n3"] and summary["subject_missing"] > 0


def test_no_face_series_uses_orientation_only():                                # RF1
    rows = [rec("f1", 0, people=0, sharp=90), rec("f2", 10, people=0, sharp=80)]
    run(rows)
    assert kept(rows) == ["f1"]


def test_v5_snapshot_runs_v5():                                                 # N1
    rows = [rec("v1", 0, sharp=90), rec("v2", 10, sharp=80)]
    run(rows, V5)
    assert kb.KEY5 in rows[0].quality_evidence and kb.KEY6 not in rows[0].quality_evidence


def test_rerun_clears_v6():                                                     # N4
    rows = [rec("r1", 0, sharp=90), rec("r2", 10, sharp=80)]
    run(rows)
    run(rows, V5)
    assert all(kb.KEY6 not in r.quality_evidence and kb.SUMMARY_KEY6 not in r.quality_evidence for r in rows)


# --- Task 3: source pixels and refilter log --------------------------------------------------------

def test_source_fallback_v6_only(tmp_path):
    p = tmp_path / "src1.JPG"
    Image.open(BytesIO(png([(0.42, 0.20, 0.096, 0.12)]))).convert("RGB").save(p, format="JPEG")
    rows = [rec("src1", 0, thumbnail=False, path=p)]
    summary = run(rows)
    assert summary["look_source"] == 1 and summary["look_missing"] == 0
    summary = run(rows, V5)
    assert summary["look_missing"] == 1


def test_source_missing_file_counts_missing(tmp_path):                          # RF3
    rows = [rec("gone", 0, thumbnail=False, path=tmp_path / "gone.JPG")]
    summary = run(rows)
    assert summary["look_missing"] == 1 and kept(rows) == ["gone"]


def test_refilter_log_has_summary(tmp_path):                                    # B6
    from otis_culling.diagnostics import timing
    rows = [rec("l1", 0, sharp=90), rec("l2", 10, sharp=80)]
    s = settings()
    kb.apply_keep_budget(rows, s, rank=by_sharpness)
    path = tmp_path / "v9-refilter-x.jsonl"
    timing.mark_committed(path, kind="refilter", run_id="run", generation=1, trace_id="x", records=rows, settings=s)
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [e["event"] for e in events] == ["RUN_COMMITTED", "KEEP_BUDGET_SUMMARY"]
    assert events[1]["version"] == 6 and events[1]["keep_after"] == 1
