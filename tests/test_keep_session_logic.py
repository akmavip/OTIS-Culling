"""Non-Qt tests for v11.12 posed-session keep budget (plan 2026-12-08-otis-v11-12-posed-session-budget)."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from otis_culling.core import PhotoDecision, policy_disposition
from otis_culling.culling import keep_session as ks

PROFILE = {"id": "otis", "mode": "less_review", "policy_version": 1,
           "version": 1, "delivery_selector_version": 4}
V3 = {"version": 3, "enabled": True, "target_max_percent": 100, "target_min_percent": 1}
SHOOT = {"enabled": True, "solo_cap": 1, "duo_cap": 2, "group_cap": 1, "static_cap": 1,
         "context_gap_s": 30, "context_max_span_s": 180}
CAPS = {"SOLO": 1, "DUO": 2}
MID = (0.45, 0.30, 0.10, 0.10)        # medium framing (face height 0.10)
CLOSE = (0.40, 0.20, 0.20, 0.20)      # close-up (face height 0.20)


def unit(seed, noise=None, base=None):
    rng = np.random.default_rng(seed)
    v = rng.normal(size=128) if base is None else base + noise * rng.normal(size=128)
    return v / np.linalg.norm(v)


PERSON = {p: unit(i) for i, p in enumerate("ABCDE")}


def face(person, k):
    return unit(1000 + k, .02, PERSON[person])


def dino(seed):
    return unit(5000 + seed).tolist()


def rec(aid, t, *, kind="SOLO", people=("A",), action="keep", sharp=100.0, box=MID, d=0,
        override=None, protected=None, missing=()):
    decision = PhotoDecision(asset_id=aid, override=override, auto_keep=action == "keep")
    winning = "NO_ISSUE" if action == "keep" else "EYES_CLOSED"
    faces = {f"face-{i}": list(box) for i in range(len(people))}
    quality = {"policy_result": {"profile": dict(PROFILE), "action": action, "winning": winning,
                                 "rules": [] if action == "keep" else [
                                     {"code": winning, "applies": True, "sufficient": True,
                                      "enabled": True, "action": action}]},
               "burst_v3": {}, "subject_context": {"face_ids": list(faces)},
               "delivery_roster_v9": {"kind": kind, "actual_count": len(people), "visible_count": len(people),
                                      "faces": faces, "missing": list(missing)},
               "group_embedding": {"dino/test": dino(d)}}
    if protected:
        quality[protected] = {"version": 1, "role": "member"}
    clock = None if t is None else {"version": 1, "seconds": 1_700_000_000.0 + t, "kind": "LOCAL"}
    asset = SimpleNamespace(asset_id=aid, path=Path(f"{aid}.JPG"), capture_clock=clock, width=6000, height=4000)
    row = SimpleNamespace(asset=asset, status="OK", decision=decision, sharpness=sharp, phash=None,
                          color_signature=None, face_evidence={"face_observations": []},
                          quality_evidence=quality, diagnostics=[], workflow_version=3)
    row.people = people
    return row


def vecs(rows, missing_ids=()):
    return {r.asset.asset_id: {f"face-{i}": face(p, hash((r.asset.asset_id, i)) % 997)
                               for i, p in enumerate(r.people)}
            for r in rows if r.asset.asset_id not in missing_ids and r.quality_evidence["delivery_roster_v9"]["kind"] in ("SOLO", "DUO")}


def settings():
    return SimpleNamespace(workflow_version=3, decision_policy=dict(PROFILE, keep_budget=dict(V3), shoot_options=dict(SHOOT)))


def by_sharpness(members, _settings):
    return [r.asset.asset_id for r in sorted(members, key=lambda r: (-r.sharpness, r.asset.asset_id))]


def ids(rows):
    return [r.asset.asset_id for r in rows]


def series(prefix, n, start=0, step=2, **kw):
    return [rec(f"{prefix}{i:02d}", start + i * step, **kw) for i in range(n)]


def test_candidate_runs_prefilter():
    a = series("a", 25)
    unknown = [rec("u1", 11, kind="UNKNOWN", people=("A", "B"))]
    group = [rec("g1", 60, kind="GROUP", people=("A", "B", "C"))]
    b = series("b", 5, start=62)
    late = series("c", 21, start=500)                       # > 60 s after b: own run
    runs = ks.candidate_runs(a + unknown + group + b + late)
    assert [ids(r) for r in runs] == [ids(a), ids(late)]    # unknown skipped, b too short


def test_same_person_one_session():
    a = series("a", 25)
    assert [ids(s) for s in ks.build_sessions(a, vecs(a))] == [ids(a)]


def test_different_people_split_sessions():
    a = series("a", 22)
    b = series("b", 22, start=44, people=("B",))
    sessions = ks.build_sessions(a + b, vecs(a + b))
    assert [ids(s) for s in sessions] == [ids(a), ids(b)]


def test_unknown_frames_skipped_never_trimmed():
    a = series("a", 24)
    printed = [rec(f"p{i}", 1 + i * 8, kind="UNKNOWN", people=("A", "B")) for i in range(3)]
    rows = sorted(a + printed, key=lambda r: r.asset.capture_clock["seconds"])
    runs = ks.candidate_runs(rows)
    assert [ids(r) for r in runs] == [ids(a)]
    sessions = ks.build_sessions(runs[0], vecs(rows))
    reserved = {r.asset.asset_id for s in sessions for r, _ in ks.select_session(s, settings(), by_sharpness, CAPS)}
    assert reserved and not reserved & {"p0", "p1", "p2"}


def test_single_mismatch_bridged_two_split():
    a1, a2 = series("a", 10), series("z", 12, start=22)
    stranger = [rec("x1", 20, people=("C",))]
    rows = a1 + stranger + a2
    assert [ids(s) for s in ks.build_sessions(rows, vecs(rows))] == [ids(a1) + ids(a2)]
    b = series("b", 12, start=22, people=("B",))
    rows = a1 + b
    assert [ids(s) for s in ks.build_sessions(rows, vecs(rows))] == [ids(a1), ids(b)]
    missing = a1 + a2                                         # missing vectors: skipped, no split
    assert [ids(s) for s in ks.build_sessions(missing, vecs(missing, {"a03", "a04"}))] == [
        [x for x in ids(a1) if x not in ("a03", "a04")] + ids(a2)]


def test_scene_split_by_gap_and_dino():
    rows = (series("s", 5, d=1) + series("t", 5, start=10, d=2)       # different DINO -> new scene
            + series("u", 5, start=70, d=2))                          # 52 s gap -> new scene
    assert [ids(s) for s in ks.split_scenes(rows)] == [ids(rows[:5]), ids(rows[5:10]), ids(rows[10:])]


def test_select_solo_cap_plus_framing_extra():
    scene = series("a", 20, d=1)
    for i, r in enumerate(scene):
        r.sharpness = 100 - i
    reserved = ks.select_session(scene, settings(), by_sharpness, CAPS)
    assert {r.asset.asset_id for r, _ in reserved} == set(ids(scene[1:]))
    assert all(anchor.asset.asset_id == "a00" for _, anchor in reserved)
    scene[15].quality_evidence["delivery_roster_v9"]["faces"]["face-0"] = list(CLOSE)
    reserved = ks.select_session(scene, settings(), by_sharpness, CAPS)
    assert {r.asset.asset_id for r, _ in reserved} == set(ids(scene[1:])) - {"a15"}


def test_session_cap_six_firsts_first():
    rows = []
    for k in range(8):                                        # 8 scenes, sizes 10,9,...,3
        rows += series(f"s{k}_", 10 - k, start=k * 30, d=k)
    assert len(ks.split_scenes(rows)) == 8
    reserved = {r.asset.asset_id for r, _ in ks.select_session(rows, settings(), by_sharpness, CAPS)}
    kept = [r for r in rows if r.asset.asset_id not in reserved]
    assert len(kept) == 6
    assert {r.asset.asset_id.split("_")[0] for r in kept} == {f"s{k}" for k in range(6)}


def test_protected_photos_count_toward_scene():
    scene = series("a", 20, d=1)
    scene[7].decision.override = True
    scene[9].quality_evidence["table_coverage"] = {"version": 1, "role": "member"}
    reserved = ks.select_session(scene, settings(), by_sharpness, CAPS)
    trimmed = {r.asset.asset_id for r, _ in reserved}
    assert "a07" not in trimmed and "a09" not in trimmed
    assert trimmed == set(ids(scene)) - {"a07", "a09"}       # solo_cap 1 already filled
    assert {anchor.asset.asset_id for _, anchor in reserved} == {"a07"}


def test_short_session_untouched():
    assert ks.select_session(series("a", 19, d=1), settings(), by_sharpness, CAPS) == []
    duo = series("d", 20, kind="DUO", people=("A", "B"), d=1)
    assert len(ks.select_session(duo, settings(), by_sharpness, CAPS)) == 18   # duo_cap 2
    review = series("r", 20, d=1, action="review")
    assert ks.select_session(review, settings(), by_sharpness, CAPS) == []      # only keeps are trimmed


# --- Task 2: keep budget v3 pipeline, disposition, settings ---------------------------------

from otis_culling.culling import keep_budget as kb  # noqa: E402

V2 = {"version": 2, "enabled": True, "target_max_percent": 100, "target_min_percent": 1}


def ph(bits):
    return int("1" * bits + "0" * (256 - bits), 2).to_bytes(32, "big")


class FakeIdentity:
    """Stands in for IdentityRun: returns stored vectors for the requested faces only."""
    def __init__(self, vectors, cached_only=False):
        self.vectors, self.cached_only, self.cache, self.calls = vectors, cached_only, None, []

    def collect(self, row, *, requested_face_ids=None):
        self.calls.append((row.asset.asset_id, frozenset(requested_face_ids)))
        own = self.vectors.get(row.asset.asset_id, {})
        return {f: v for f, v in own.items() if f in requested_face_ids}


def run3(rows, identity, options=None, **over):
    s = settings()
    s.decision_policy["keep_budget"] = dict(options or V3, **over)
    return kb.apply_keep_budget(rows, s, rank=by_sharpness, identity=identity)


def final(r):
    return policy_disposition(r.status, r.decision, r.quality_evidence)


def mark3(r):
    return r.quality_evidence[kb.KEY3]


def pipeline_rows():
    posed = series("a", 25, d=1)
    for i, r in enumerate(posed):
        r.sharpness = 100 - i
    posed[0].phash = posed[1].phash = ph(10)            # a01 duplicates a00
    groups = [rec("g1", 1000, kind="GROUP", people=("A", "B", "C"), d=7),
              rec("g2", 1010, kind="GROUP", people=("B", "C", "D"), d=8, sharp=50)]
    rejects = [rec(f"x{i}", 5000 + i * 1000, kind="UNKNOWN", action="reject") for i in range(3)]
    return posed, groups, rejects


def test_v3_pipeline_duplicate_then_session_then_ceiling():
    posed, groups, rejects = pipeline_rows()
    rows = posed + groups + rejects                       # 30 photos, ceiling 9% -> 2 keeps
    identity = FakeIdentity(vecs(rows))
    summary = run3(rows, identity, target_max_percent=9)
    assert mark3(posed[1])["cause"] == "SIMILAR" and mark3(posed[1])["anchor_id"] == "a00"
    session = [r for r in posed[2:] if mark3(r)["cause"] == "SESSION"]
    assert len(session) == 23 and all(mark3(r)["anchor_id"] == "a00" for r in session)
    assert mark3(posed[0])["role"] == "keep" and final(posed[0])[0] == "keep"
    assert [mark3(g)["cause"] for g in groups].count("CEILING") == 1
    assert {r.asset.asset_id for r in rows if final(r)[0] == "keep"} <= {"a00", "g1", "g2"}
    assert sum(final(r)[0] == "keep" for r in rows) == 2
    assert {aid for aid, _ in identity.calls} == set(ids(posed))          # PD-12 prefilter only
    assert all(req == {"face-0"} for _, req in identity.calls)
    assert summary["version"] == 3 and summary["reserved_session"] == 23
    assert summary["posed_sessions"] == 1 and summary["scenes"] == 1 and summary["session_abstain"] == 0
    assert summary["identity_frames"] == 25 and summary["identity_missing"] == 0
    assert summary["reserved_ceiling"] == 1 and summary["keep_after"] == 2
    assert all(kb.KEY2 not in r.quality_evidence for r in rows)


def test_v2_options_skip_session_pass():
    posed, groups, rejects = pipeline_rows()
    rows = posed + groups + rejects
    identity = FakeIdentity(vecs(rows))
    summary = run3(rows, identity, V2)
    assert summary["version"] == 2 and identity.calls == []
    assert all(kb.KEY3 not in r.quality_evidence for r in rows)
    assert sum(final(r)[0] == "keep" for r in rows) == 26                # only a01 reserved


def test_no_identity_abstains():
    posed, groups, rejects = pipeline_rows()
    rows = posed + groups + rejects
    summary = run3(rows, None)
    assert summary["session_abstain"] == 1 and summary["reserved_session"] == 0
    assert mark3(posed[1])["cause"] == "SIMILAR"
    assert sum(final(r)[0] == "keep" for r in rows) == 26
    blind = FakeIdentity({})                                             # SFace gave nothing
    summary = run3(rows, blind)
    assert summary["session_abstain"] == 1 and summary["identity_missing"] == 25
    assert sum(final(r)[0] == "keep" for r in rows) == 26


def test_v3_reserve_disposition_and_manual_keep():
    r = rec("a", 0)
    r.quality_evidence[kb.KEY3] = {"version": 3, "role": "reserve", "cause": "SESSION"}
    assert final(r) == ("reject", kb.REASON) and kb.is_reserve(r.decision, r.quality_evidence)
    r.quality_evidence["merge_protected"] = True
    assert not kb.is_reserve(r.decision, r.quality_evidence)
    del r.quality_evidence["merge_protected"]
    r.decision.override = True
    assert final(r)[0] == "keep"
    r.decision.override = None
    r.quality_evidence["policy_result"]["profile"]["delivery_selector_version"] = 3
    assert final(r)[0] == "keep"
    posed = series("a", 25, d=1)
    for i, row in enumerate(posed):
        row.sharpness = 100 - i
    identity = FakeIdentity(vecs(posed))
    run3(posed, identity)
    assert final(posed[5]) == ("reject", kb.REASON)
    posed[5].decision.override = True                                    # owner presses Giữ
    run3(posed, identity)
    assert mark3(posed[5])["role"] == "protected" and final(posed[5])[0] == "keep"
    assert final(posed[0]) == ("reject", kb.REASON)                      # manual keep fills solo_cap 1
    assert mark3(posed[0])["anchor_id"] == "a05"


def test_validate_keep_budget_v3_shape():
    from otis_culling.domain.settings import (KEEP_BUDGET_DEFAULTS_V2, KEEP_BUDGET_DEFAULTS_V3,
                                              SettingsValidationError, validate_keep_budget_options)
    assert KEEP_BUDGET_DEFAULTS_V3 == {"version": 3, "enabled": True, "target_max_percent": 30,
                                       "target_min_percent": 25}
    validate_keep_budget_options(KEEP_BUDGET_DEFAULTS_V3)
    validate_keep_budget_options(KEEP_BUDGET_DEFAULTS_V2)
    for bad in ({"version": 4}, {"version": True}, {"per_series_cap": 2}, {"enabled": 1},
                {"target_min_percent": 40}, {"target_max_percent": 101}):
        with pytest.raises(SettingsValidationError):
            validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V3, **bad))


def _store():
    import sqlite3
    from otis_culling.otis_profiles import ProfileStore
    db = sqlite3.connect(":memory:")
    return db, ProfileStore(db, SimpleNamespace(), ui_less_review_default=True, enable_shoot_v4=True)


def _table(db, name, payload):
    import json
    db.execute(f"CREATE TABLE {name} (slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
    db.execute(f"INSERT INTO {name} VALUES(1,?)", (json.dumps(payload),))


def test_factory_v4_seeds_from_v2_then_v1():   # v11.12 test; factory is v4 since v11.14, v5 since v11.15, v6 since v11.16
    import json
    from otis_culling.domain.settings import KEEP_BUDGET_DEFAULTS, validate_decision_policy
    from otis_culling.otis_profiles import FACTORY
    db, store = _store()
    v2 = {"version": 2, "enabled": False, "target_max_percent": 40, "target_min_percent": 20}
    _table(db, "factory_keep_budget_v2", v2)
    _table(db, "factory_keep_budget_v1", dict(KEEP_BUDGET_DEFAULTS, target_max_percent=35))
    snap = store.snapshot(FACTORY, "less_review")
    assert snap["keep_budget"] == dict(v2, version=8, pose_cap=1, moment_scope="series", keep_orientations=True, decor_layout=True, fit_mode="content", fit_percent=25, fit_count=300, fit_absolute=False)
    validate_decision_policy(snap)
    assert json.loads(db.execute("SELECT payload FROM factory_keep_budget_v2").fetchone()[0]) == v2
    db, store = _store()
    _table(db, "factory_keep_budget_v1", dict(KEEP_BUDGET_DEFAULTS, target_max_percent=35, target_min_percent=20))
    assert store.snapshot(FACTORY, "less_review")["keep_budget"] == {
        "version": 8, "enabled": True, "target_max_percent": 35, "target_min_percent": 20, "pose_cap": 1, "moment_scope": "series", "keep_orientations": True, "decor_layout": True, "fit_mode": "content", "fit_percent": 25, "fit_count": 300, "fit_absolute": False}
    _, store = _store()
    snap = store.snapshot(FACTORY, "less_review")
    assert snap["keep_budget"] == {"version": 9, "enabled": True, "target_max_percent": 30, "target_min_percent": 25,
                                   "pose_cap": 1, "moment_scope": "series", "keep_orientations": True, "decor_layout": True, "fit_mode": "range", "fit_percent": 25, "fit_count": 300, "fit_absolute": False}
    draft = dict(snap, keep_budget=dict(snap["keep_budget"], fit_mode="content", target_max_percent=40))
    store.save_factory_delivery(draft, expected=snap)
    assert store.snapshot(FACTORY, "less_review")["keep_budget"]["target_max_percent"] == 40
    snap = store.snapshot(FACTORY, "less_review")
    with pytest.raises(ValueError):
        store.save_factory_delivery(dict(snap, keep_budget=dict(snap["keep_budget"], version=2)), expected=snap)


def test_refilter_cache_only_same_result():
    posed, groups, rejects = pipeline_rows()
    rows = posed + groups + rejects
    vectors = vecs(rows)
    run3(rows, FakeIdentity(vectors))
    first = {r.asset.asset_id: final(r) for r in rows}
    run3(rows, FakeIdentity(vectors, cached_only=True))                 # refilter reads the run cache
    assert {r.asset.asset_id: final(r) for r in rows} == first


# --- Task 3: user-facing text ----------------------------------------------------------------

def test_detail_text_v3_session():
    from otis_culling.desktop.detail_decision import detail_summary
    from otis_culling.desktop.review_filters import MEANINGS
    posed, groups, rejects = pipeline_rows()
    rows = posed + groups + rejects
    run3(rows, FakeIdentity(vecs(rows)), target_max_percent=9)
    assert detail_summary(posed[5], None) == (
        "Dự phòng · Cùng phiên chụp với a00.JPG, cảnh này đã đủ ảnh. Bấm Giữ để đưa về Đạt.")
    assert detail_summary(posed[1], None) == "Dự phòng · Trùng với a00.JPG. Bấm Giữ để đưa về Đạt."
    trimmed = next(g for g in groups if mark3(g)["cause"] == "CEILING")
    assert detail_summary(trimmed, None) == (
        "Dự phòng · Cắt theo trần đầu ra (đoạn nhiều ảnh Đạt). Bấm Giữ để đưa về Đạt.")
    assert "hoặc đã đủ ảnh cho phiên chụp" in MEANINGS["KEEP_BUDGET_RESERVE"]


def test_budget_status_v3():
    posed, groups, rejects = pipeline_rows()
    rows = posed + groups + rejects
    run3(rows, FakeIdentity(vecs(rows)), target_max_percent=9, target_min_percent=5)
    assert kb.budget_status(rows) == "Ngân sách: Đạt 2/30 (6.7%) · Dự phòng 25"
    for g in groups:                                                     # both group photos kept by hand
        g.decision.override = True
    run3(rows, FakeIdentity(vecs(rows)), target_max_percent=5, target_min_percent=5)
    assert kb.budget_status(rows) == (
        "Ngân sách: Đạt 3/30 (10.0%) · Dự phòng 24 · vượt trần (còn ảnh không thể cắt)")


# --- v11.14: posed-session cap setting (plan 2026-12-09-otis-v11-14-session-cap-setting) -------
V4 = dict(V3, version=4, session_cap=6)


def eight_scene_session():
    rows = []
    for k in range(8):                                        # 8 scenes, sizes 10,9,...,3
        rows += series(f"s{k}_", 10 - k, start=k * 30, d=k)
    return rows


def test_select_session_cap_parameter():
    rows = eight_scene_session()
    for cap in (6, 3, 1):
        reserved = {r.asset.asset_id for r, _ in ks.select_session(rows, settings(), by_sharpness, CAPS, cap=cap)}
        kept = [r for r in rows if r.asset.asset_id not in reserved]
        assert len(kept) == cap
        assert {r.asset.asset_id.split("_")[0] for r in kept} == {f"s{k}" for k in range(cap)}


def test_session_cap_from_settings():
    def kept_with(options):
        rows = eight_scene_session()
        summary = run3(rows, FakeIdentity(vecs(rows)), options)
        return {r.asset.asset_id for r in rows if final(r)[0] == "keep"}, summary, rows
    v3, s3, _ = kept_with(V3)
    v4, s4, rows4 = kept_with(V4)
    assert v4 == v3 and len(v3) == 6                                   # B1: default 6 == v3 result
    assert s3["session_cap"] == 6 and s4["session_cap"] == 6 and s4["version"] == 3
    assert all(kb.KEY3 in r.quality_evidence and kb.KEY2 not in r.quality_evidence for r in rows4)
    one, s1, rows1 = kept_with(dict(V4, session_cap=1))
    assert len(one) == 1 and one < v3 and s1["session_cap"] == 1
    assert all(mark3(r)["cause"] in ("SESSION", "SIMILAR") for r in rows1 if final(r)[0] != "keep")


def test_validate_keep_budget_v4_shape():
    from otis_culling.domain.settings import (KEEP_BUDGET_DEFAULTS_V4, SettingsValidationError,
                                              validate_keep_budget_options)
    assert KEEP_BUDGET_DEFAULTS_V4 == {"version": 4, "enabled": True, "target_max_percent": 30,
                                       "target_min_percent": 25, "session_cap": 6}
    for ok in (6, 1, 20):
        validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V4, session_cap=ok))
    for bad in ({"session_cap": 0}, {"session_cap": 21}, {"session_cap": True}, {"session_cap": 2.0},
                {"version": 5}, {"target_min_percent": 40}):
        with pytest.raises(SettingsValidationError):
            validate_keep_budget_options(dict(KEEP_BUDGET_DEFAULTS_V4, **bad))
    with pytest.raises(SettingsValidationError):                       # N3: v3 never carries the cap
        validate_keep_budget_options(dict(V3, session_cap=6))
    with pytest.raises(SettingsValidationError):
        validate_keep_budget_options({k: v for k, v in KEEP_BUDGET_DEFAULTS_V4.items() if k != "session_cap"})


def test_factory_v4_seeds_from_v3_once():   # v11.14 test; the factory is v5 since v11.15 (PD-02)
    import json
    from otis_culling.domain.settings import validate_decision_policy
    from otis_culling.otis_profiles import FACTORY
    db, store = _store()
    v3 = {"version": 3, "enabled": False, "target_max_percent": 40, "target_min_percent": 20}
    _table(db, "factory_keep_budget_v3", v3)
    snap = store.snapshot(FACTORY, "less_review")
    assert snap["keep_budget"] == dict(v3, version=8, pose_cap=1, moment_scope="series", keep_orientations=True, decor_layout=True, fit_mode="content", fit_percent=25, fit_count=300, fit_absolute=False)
    validate_decision_policy(snap)
    store.save_factory_delivery(dict(snap, keep_budget=dict(snap["keep_budget"], pose_cap=2)), expected=snap)
    assert store.snapshot(FACTORY, "less_review")["keep_budget"]["pose_cap"] == 2
    assert json.loads(db.execute("SELECT payload FROM factory_keep_budget_v3").fetchone()[0]) == v3   # N2
    snap = store.snapshot(FACTORY, "less_review")
    with pytest.raises(ValueError):
        store.save_factory_delivery(dict(snap, keep_budget=dict(v3, version=3)), expected=snap)
    _, store = _store()
    assert store.snapshot(FACTORY, "less_review")["keep_budget"] == {
        "version": 9, "enabled": True, "target_max_percent": 30, "target_min_percent": 25, "pose_cap": 1, "moment_scope": "series", "keep_orientations": True, "decor_layout": True, "fit_mode": "range", "fit_percent": 25, "fit_count": 300, "fit_absolute": False}


def test_editor_text_matches_budget():
    from otis_culling.desktop.profile_editor import delivery_lines, keep_budget_lines
    lines = delivery_lines({}, dict(SHOOT), budget=V4, v10=True)
    assert lines[0] == "Thu gọn theo cụm nội dung: Bật"
    assert "Tối đa ảnh đơn / cụm (V10): 1 ảnh" in lines
    assert not any("tham khảo" in x or "không ép" in x for x in lines)
    assert not any("gián đoạn" in x or "Thời lượng" in x for x in lines)        # V10 has no time boundary
    assert "Tối đa Đạt mỗi phiên tạo dáng: 6 ảnh" in keep_budget_lines(V4)
    assert not any("phiên tạo dáng" in x for x in keep_budget_lines(V3))
