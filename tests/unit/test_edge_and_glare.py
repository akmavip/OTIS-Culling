import numpy as np

from otis_culling.engine import glare_fraction
from otis_culling.models.scene_subjects import analyze_scene_subjects
from v3_records import face, photo, settings


def test_glare_fraction():
    rgb = np.zeros((10, 10, 3), np.uint8)
    rgb[:2] = 255
    assert glare_fraction(rgb) == .2


def test_guest_at_edge_flagged(tmp_path):
    record = photo(tmp_path, "a.jpg")
    record.face_evidence["face_observations"] = [face()]
    record.quality_evidence["variant_observation"] = {"version": 1, "status": "MEASURED", "people": [
        {"face_index": 0, "region": [.35, .15, .3, .8], "pose": {}, "hands": {}},
        {"face_index": None, "region": [.0, .3, .12, .6], "pose": {}, "hands": {}}]}
    analyze_scene_subjects([record], settings("automatic"))
    assert "EDGE_INTRUDER" in record.decision.issues
    record.quality_evidence["variant_observation"]["people"].pop()
    analyze_scene_subjects([record], settings("automatic"))
    assert "EDGE_INTRUDER" not in record.decision.issues
