from otis_culling.models.scene_subjects import assign_auto_roles
from v3_records import face, photo


def test_small_or_soft_faces_need_independent_role_evidence(tmp_path):
    record = photo(tmp_path, "a.jpg")
    record.face_evidence["face_observations"] = [
        face(face_id="face-0", face_region=[.40, .20, .10, .14], normalized_face_blur=.20),
        face(face_id="face-1", face_region=[.10, .20, .04, .06], normalized_face_blur=.20),
        face(face_id="face-2", face_region=[.70, .20, .09, .13], normalized_face_blur=.08)]
    assign_auto_roles(record)
    roles = [f["significance"] for f in record.face_evidence["face_observations"]]
    assert roles == ["SUBJECT", "UNKNOWN", "SUBJECT"]


def test_static_portrait_frame_is_not_proven_background(tmp_path):
    record = photo(tmp_path, "a.jpg")
    record.face_evidence["face_observations"] = [
        face(face_id="face-0"), face(face_id="face-1", face_region=[.42, .05, .10, .14],
                                     attendance=[5, 5], track_center_spread=.001)]
    record.quality_evidence["variant_observation"] = {"people": [{"face_index": 0, "region": [.35, .15, .25, .8]}]}
    assign_auto_roles(record)
    second = record.face_evidence["face_observations"][1]
    assert second["significance"] in {"SUBJECT","UNKNOWN"}
    assert record.quality_evidence["subject_roles_v5"]["face-1"]["role"] not in {"BACKGROUND","PICTURED"}
