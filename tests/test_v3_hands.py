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
