from types import SimpleNamespace

from otis_culling.core import disposition
from otis_culling.culling import burst
from otis_culling.culling.similarity import CandidateEvidence, PairDecision, classify_pair
from otis_culling.culling.variants import PairFinding
from v3_records import face, photo, settings

REVIEW = PairFinding("REVIEW", "Cần so.")


def _person_photo(tmp_path, name, t, **face_values):
    record = photo(tmp_path, name, t=t)
    record.face_evidence["face_observations"] = [face(scene_person_id="p1", match_confidence="HIGH", **face_values)]
    record.quality_evidence["subject_context"] = {"face_ids": ["face-0"], "body_ids": ["body-0"]}
    record.quality_evidence["variant_observation"] = {"version": 1, "status": "MEASURED", "people": [
        {"face_index": 0, "region": [.3, .2, .3, .7], "pose": {"15": [-.5, 1.0], "16": [.5, 1.0]}, "hands": {}}]}
    return record


def test_d2_far_hash_close_in_time_is_ambiguous():
    a = CandidateEvidence(bytes(32), 100.0, (100., 100., 100., 20., 20., 20.))
    b = CandidateEvidence((2 ** 100 - 1).to_bytes(32, "little"), 104.0, (104., 100., 100., 20., 20., 20.))
    assert classify_pair(a, b) is PairDecision.AMBIGUOUS


def test_burst_merges_small_change(tmp_path):
    a = _person_photo(tmp_path, "a.jpg", 100.0, smile=.1)
    b = _person_photo(tmp_path, "b.jpg", 101.2, smile=.3)
    found = burst.burst_moment(a, b, REVIEW, settings())
    assert found.state == "MOMENT" and found.basis == "burst_time"


def test_eye_flip_or_two_small_signals_keep_both(tmp_path):
    a = _person_photo(tmp_path, "a.jpg", 100.0, eye_status="OPEN")
    b = _person_photo(tmp_path, "b.jpg", 101.0, eye_status="CLOSED")
    assert burst.burst_moment(a, b, REVIEW, settings()).state == "VARIANT"
    c = _person_photo(tmp_path, "c.jpg", 100.0, smile=.0, yaw=0.0)
    d = _person_photo(tmp_path, "d.jpg", 101.0, smile=.45, yaw=30.0)
    assert burst.burst_moment(c, d, REVIEW, settings()).state == "VARIANT"


def test_burst_requires_trusted_time(tmp_path):
    a = _person_photo(tmp_path, "a.jpg", 100.0)
    b = _person_photo(tmp_path, "b.jpg", 100.0)
    b.asset.timestamp_confidence = "FALLBACK_MTIME"
    assert burst.burst_moment(a, b, REVIEW, settings()) is REVIEW


def test_burst_allows_companions_same_root(tmp_path):
    a = _person_photo(tmp_path, "a.jpg", 100.0)
    b = _person_photo(tmp_path, "b.jpg", 101.0)
    a.asset.companions = (tmp_path / "a.ARW",)
    assert burst.burst_moment(a, b, REVIEW, settings()).state == "MOMENT"
    b.asset.root = tmp_path / "other"
    assert burst.burst_moment(a, b, REVIEW, settings()) is REVIEW


def test_zoom_window_needs_matching_frame(tmp_path, monkeypatch):
    a = _person_photo(tmp_path, "a.jpg", 100.0)
    b = _person_photo(tmp_path, "b.jpg", 104.0)
    monkeypatch.setattr(burst, "framing_match", lambda *args, **kw: True)
    assert burst.burst_moment(a, b, REVIEW, settings()).state == "MOMENT"
    monkeypatch.setattr(burst, "framing_match", lambda *args, **kw: False)
    assert burst.burst_moment(a, b, REVIEW, settings()) is REVIEW


def test_scene_variants_turn_burst_into_one_kept_frame(tmp_path, monkeypatch):
    from otis_culling.culling import scenes
    a = _person_photo(tmp_path, "a.jpg", 100.0)
    b = _person_photo(tmp_path, "b.jpg", 101.0)
    for r in (a, b):
        r.quality_evidence["burst_v3"] = dict(scene_id="S-1", display_name=r.asset.path.name, state="SCENE",
                                              original_auto_keep=True, variant_id=None, set_id=None,
                                              representative_id=None, reason="")
    monkeypatch.setattr(scenes, "compare_variants", lambda x, y: REVIEW)
    monkeypatch.setattr("otis_culling.culling.moments.compare_moment", lambda x, y, style, strict: strict)
    scenes.refresh_scene_variants([a, b], settings())
    outcomes = sorted(disposition(r) for r in (a, b))
    assert outcomes == ["keep", "reject"]
    assert {r.quality_evidence["burst_v3"]["state"] for r in (a, b)} == {"MOMENT"}
