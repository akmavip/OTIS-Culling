from otis_culling.core import disposition
from otis_culling.culling.decision_policy import evaluate
from otis_culling.models.scene_subjects import analyze_scene_subjects
from v3_records import face, photo, settings


def _group(tmp_path, yaw_first, allow):
    record = photo(tmp_path, "g.jpg")
    record.face_evidence["face_observations"] = [
        face(face_id=f"face-{i}", face_region=[.1 + .25 * i, .2, .1, .14], yaw=yaw_first if i == 0 else 0.0)
        for i in range(3)]
    record.quality_evidence["variant_observation"] = {"version": 1, "status": "MEASURED", "people": []}
    opts = settings("automatic", subject_scope="all", allow_group_turned_away=allow)
    analyze_scene_subjects([record], opts)
    evaluate(record, opts)
    return record


def test_turned_person_in_group(tmp_path):
    allowed = _group(tmp_path, 80.0, True)
    assert "TURNED_AWAY" in allowed.decision.issues and disposition(allowed) == "keep"
    assert allowed.quality_evidence["turned_away_note"] == "Một người quay lệch khi cả nhóm nhìn máy"
    strict = _group(tmp_path, 80.0, False)
    assert disposition(strict) == "review"
    straight = _group(tmp_path, 10.0, False)
    assert "TURNED_AWAY" not in straight.decision.issues
