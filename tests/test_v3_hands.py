from types import SimpleNamespace

import numpy as np

from otis_culling.models import variant_landmarks as vl
from otis_culling.culling.variants import compare_variants
from test_v3_scene_duplicates import frame


def test_preview_only_and_no_full_retry(monkeypatch):
    analyzer = object.__new__(vl.VariantAnalyzer)
    analyzer.problem = None
    analyzer.image = lambda rgb: rgb
    analyzer.pose = SimpleNamespace(detect=lambda img: SimpleNamespace(pose_landmarks=[[]]))
    analyzer._person = lambda *args: dict(wrists={"right": [.4, .5], "left": [-.4, .5]},
                                         hands={}, shoulder_px=60)
    analyzer._hand = lambda *args: dict(palm_px=21)
    monkeypatch.setattr(vl, "_source_rgb", lambda *args: (_ for _ in ()).throw(AssertionError()))
    r = frame("a", "a.jpg", "a", 80)
    obs = analyzer.measure(r, np.zeros((120, 160, 3), np.uint8))
    assert obs["status"] == "MEASURED" and not obs["high_resolution_attempted"]
    assert obs["people"][0]["hand_state"] == {"right": "measured", "left": "outside"}


def pair(delta=0):
    rows = [frame("a", "a.jpg", "a", 50), frame("b", "b.jpg", "b", 90, pose=delta)]
    for r in rows:
        f = r.face_evidence["face_observations"][0]
        f.update(match_confidence="HIGH", scene_person_id="bride", visibility=f["visibility_measured"])
        p = r.quality_evidence["variant_observation"]["people"][0]
        del p["hands"]["left"]
        p["hand_state"] = {"left": "outside", "right": "measured"}
    return rows


def test_single_hand_requires_visibility_evidence():
    a, b = pair()
    assert compare_variants(a, b).state == "CONFIRMED"
    b.quality_evidence["variant_observation"]["people"][0]["hand_state"]["left"] = "unknown"
    assert compare_variants(a, b).state == "REVIEW"
    assert compare_variants(*pair(.65)).state == "VARIANT"


def test_changed_hand_survives_moment_and_pose_cap():
    from otis_culling.culling import keep_series as ks
    rows = pair(.65)
    cues = ks.Cues(rows)
    result = list(ks.select_pose(cues, rows, [rows], set(), list, 1, "series"))
    assert [r[1] for r in result] == ["keep", "keep"]


def test_group_changed_hand_not_outvoted():
    from copy import deepcopy
    from otis_culling.culling.variants import protects_action
    rows = pair(.65)
    for row in rows:
        obs = row.quality_evidence["variant_observation"]
        for i in range(1, 5):
            faces = row.face_evidence["face_observations"]
            faces.append(dict(faces[0], scene_person_id=str(i)))
            body = deepcopy(obs["people"][0])
            body["face_index"] = i
            body["hands"]["right"]["shape"][-1][0] = 0.
            obs["people"].insert(0, body)
    assert protects_action(*rows)


def test_ambiguous_ownership_not_reused(monkeypatch):
    analyzer = object.__new__(vl.VariantAnalyzer)
    analyzer.problem = None
    analyzer.image = lambda rgb: rgb
    analyzer.pose = SimpleNamespace(detect=lambda img: SimpleNamespace(pose_landmarks=[[], []]))
    analyzer._person = lambda *args: dict(wrists={"left": [.5, .5]}, hands={}, shoulder_px=60)
    analyzer._hand = lambda *args: dict(palm_px=21, region=[.4,.4,.1,.1])
    obs = analyzer.measure(frame("a", "a.jpg", "a", 80), np.zeros((120, 160, 3), np.uint8))
    assert len(obs["people"]) == 2
    assert all(not p["hands"] and p["hand_state"]["left"] == "ambiguous" for p in obs["people"])


def test_real_pose_projection_keeps_outside_wrist_evidence():
    analyzer = object.__new__(vl.VariantAnalyzer)
    analyzer.problem = None
    analyzer.image = lambda rgb: rgb
    points = [SimpleNamespace(x=.5, y=.5, visibility=1., presence=1.) for _ in range(33)]
    points[11].x, points[12].x = .4, .6
    points[15].x = -.5
    analyzer.pose = SimpleNamespace(detect=lambda img: SimpleNamespace(pose_landmarks=[points]))
    analyzer._hand = lambda *args: dict(palm_px=21)
    r = frame("a", "a.jpg", "a", 80)
    obs = analyzer.measure(r, np.zeros((120, 160, 3), np.uint8))
    person = obs["people"][0]
    assert "left" not in person["wrists"]
    assert person["hand_state"]["left"] == "outside"
    rows = pair()
    for row in rows:
        del row.quality_evidence["variant_observation"]["people"][0]["pose"]["15"]
    assert compare_variants(*rows).state == "CONFIRMED"
