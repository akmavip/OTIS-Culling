from otis_culling.models.scene_subjects import analyze_scene_subjects
from v3_records import face, photo, settings


def _scene(tmp_path, faces, bodies=()):
    record = photo(tmp_path, "a.jpg")
    record.face_evidence["face_observations"] = faces
    record.quality_evidence["variant_observation"] = {"version": 1, "status": "MEASURED", "people": list(bodies)}
    analyze_scene_subjects([record], settings("automatic", subject_scope="all"))
    return record


def test_away_only_for_three_or_more_subjects(tmp_path):
    one = _scene(tmp_path, [face(head_direction="SIDE")])
    assert "AWAY_FROM_CAMERA" not in one.decision.issues
    three = [face(face_id=f"face-{i}", face_region=[.1 + .25 * i, .2, .1, .14],
                  head_direction="SIDE" if i == 0 else "FRONT") for i in range(3)]
    group = _scene(tmp_path, three)
    assert "AWAY_FROM_CAMERA" in group.decision.issues


def test_body_without_face_no_longer_flags(tmp_path):
    body = {"region": [.6, .3, .2, .6], "face_index": None, "pose": {}, "hands": {}}
    record = _scene(tmp_path, [face()], [body])
    assert "FACE_NOT_VISIBLE" not in record.decision.issues
    assert record.quality_evidence["unlocated_faces"]
