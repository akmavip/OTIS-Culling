import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))

from otis_culling.photo_grid import defect_face_regions, edge_boxes
from v3_records import photo


def test_only_the_faces_that_caused_the_defect(tmp_path):
    item = photo(tmp_path, "a.jpg", issues={"BLUR", "EDGE_INTRUDER"})
    item.face_regions = [[.1, .1, .1, .1], [.5, .5, .1, .1]]
    item.quality_evidence["policy_result"] = {"subject_regions": [
        {"code": "BLUR", "face_id": "f1", "box": [.5, .5, .1, .1]},
        {"code": "EYES_CLOSED", "face_id": "f2", "box": [.1, .1, .1, .1]},
    ]}
    item.quality_evidence["edge_regions"] = [
        {"box": [0, .2, .1, .6]},
        {"box": [float("nan"), 0, 1, 1]},
        {"box": [0, 0, -1, 1]},
        {"box": ["0", 0, 1, 1]},
        {"box": [0, 0, 1]},
    ]
    assert defect_face_regions(item, {"BLUR"}) == [[.5, .5, .1, .1]]
    assert edge_boxes(item) == [[0, .2, .1, .6]]
    item.decision.issues.remove("EDGE_INTRUDER")
    assert edge_boxes(item) == []
    del item.quality_evidence["policy_result"]
    assert defect_face_regions(item, {"BLUR"}) == item.face_regions


def test_policy_without_valid_defect_regions_does_not_fall_back_to_all_faces(tmp_path):
    item = photo(tmp_path, "a.jpg", issues={"BLUR"})
    item.face_regions = [[.1, .1, .1, .1]]
    item.quality_evidence["policy_result"] = {"subject_regions": [
        {"code": "BLUR", "box": [float("inf"), .2, .1, .1]},
        {"code": "BLUR", "box": [0, 0, 0, .1]},
        {"code": "EYES_CLOSED", "box": [.5, .5, .1, .1]},
    ]}
    assert defect_face_regions(item, {"BLUR"}) == []
