from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))
from v3_records import face, photo, settings
from otis_culling.models.scene_subjects import analyze_scene_subjects


def central(sharpness=.20):
    return face(face_id="central", face_region=[.46, .28, .08, .12],
                normalized_face_blur=sharpness)


def unmeasured(box=(.82, .24, .18, .26)):
    return face(face_id="unmeasured", face_region=list(box), validity="UNKNOWN",
                measurement="DETECTION_ONLY", normalized_face_blur=None)


def analyze(tmp_path, faces, *, people=(), roles=None, **params):
    row = photo(tmp_path)
    row.face_evidence["face_observations"] = faces
    row.quality_evidence["variant_observation"] = {"status": "MEASURED", "people": list(people)}
    if roles:
        row.quality_evidence["subject_policy"] = {"roles": roles}
    analyze_scene_subjects([row], settings("standard", **params))
    return row


@pytest.mark.parametrize("sharpness,blurred", [(.002, True), (.20, False)])
def test_disconnected_cut_detection_cannot_displace_measured_anchor(tmp_path, sharpness, blurred):
    row = analyze(tmp_path, [central(sharpness), unmeasured()])
    evidence = row.quality_evidence
    assert evidence["subject_roles_v5"]["central"]["role"] == "PRIMARY"
    assert evidence["subject_roles_v5"]["unmeasured"]["role"] == "UNKNOWN"
    assert evidence["subject_context"]["face_ids"] == ["central"]
    assert any(edge["object_id"] == "unmeasured" and edge["region"] == "face"
               for edge in evidence["edge_regions"])
    assert ("BLUR" in row.decision.issues) == blurred
    assert evidence["subject_quality_v5"]["subjects"]["central"]["defects"] == (["BLUR"] if blurred else [])


def test_nearby_unmeasured_participant_remains_in_face_only_context(tmp_path):
    row = analyze(tmp_path, [central(), unmeasured((.57, .30, .055, .075))])
    evidence = row.quality_evidence
    assert evidence["subject_roles_v5"]["central"]["role"] == "PRIMARY"
    assert evidence["subject_roles_v5"]["unmeasured"]["role"] in {"PRIMARY", "SECONDARY"}
    assert evidence["subject_context"]["face_ids"] == ["central", "unmeasured"]


@pytest.mark.parametrize("params", [{"subject_scope": "all"}, {"scene_intent": "group_camera"}])
def test_explicit_group_and_all_scopes_retain_both_faces(tmp_path, params):
    row = analyze(tmp_path, [central(), unmeasured()], **params)
    assert row.quality_evidence["subject_context"]["face_ids"] == ["central", "unmeasured"]
    assert not row.quality_evidence["edge_regions"]


@pytest.mark.parametrize("role", ["SUBJECT", "PINNED"])
def test_manually_selected_unmeasured_face_keeps_priority(tmp_path, role):
    row = analyze(tmp_path, [central(), unmeasured()], roles={"unmeasured": role})
    assert row.quality_evidence["subject_roles_v5"]["unmeasured"]["role"] == "PRIMARY"
    assert row.quality_evidence["subject_context"]["face_ids"] == ["unmeasured"]


def test_linked_body_keeps_unmeasured_face_in_context(tmp_path):
    row = analyze(tmp_path, [central(), unmeasured((.68, .26, .12, .17))],
                  people=[{"face_index": 1, "region": [.59, .20, .30, .72]}])
    assert row.quality_evidence["subject_roles_v5"]["unmeasured"]["role"] == "PRIMARY"
    assert "unmeasured" in row.quality_evidence["subject_context"]["face_ids"]


def test_unmeasured_end_of_standing_row_is_a_participant(tmp_path):
    members = [face(face_id=str(i), face_region=[.16 + .20*i, .28, .08, .12]) for i in range(4)]
    members.append(unmeasured((.92, .28, .08, .12)))
    row = analyze(tmp_path, members)
    assert row.quality_evidence["subject_roles_v5"]["unmeasured"]["role"] == "PRIMARY"
    assert row.quality_evidence["subject_context"]["face_ids"] == [f["face_id"] for f in members]
    assert not row.quality_evidence["edge_regions"]


def test_sole_unmeasured_face_is_retained_without_edge_inference(tmp_path):
    row = analyze(tmp_path, [unmeasured()])
    assert row.quality_evidence["subject_context"]["face_ids"] == ["unmeasured"]
    assert not row.quality_evidence["edge_regions"]
