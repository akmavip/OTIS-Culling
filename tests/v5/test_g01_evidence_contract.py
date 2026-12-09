from types import SimpleNamespace
from copy import deepcopy

from otis_culling.domain.evidence_v5 import validate_observation


def record(eyes="NO_FACE", people=(), pose_status="MEASURED", diagnostics=(), faces=()):
    return SimpleNamespace(status="OK", face_evidence={"eye_status":eyes, "face_observations":list(faces)},
                           quality_evidence={"variant_observation":{"status":pose_status, "people":list(people)}},
                           diagnostics=list(diagnostics), decision=SimpleNamespace(override=True))


def test_empty_successful_scene_is_not_applicable_not_failed():
    result=validate_observation(record())
    assert result["version"] == 5
    assert result["measurements"]["face"] == "NOT_APPLICABLE"
    assert result["measurements"]["subject"] == "NOT_APPLICABLE"


def test_real_body_without_face_is_unknown_not_back_by_absence():
    r=record(people=[{"region":[.2,.2,.4,.7], "back_view":True}])
    result=validate_observation(r)
    assert result["measurements"]["face"] == "UNKNOWN"
    assert result["measurements"]["subject"] == "UNKNOWN"


def test_provider_failure_and_unavailable_pose_are_distinct():
    result=validate_observation(record(eyes="UNAVAILABLE",pose_status="UNAVAILABLE",
                                       diagnostics=["FACE_MODEL_ERROR:RuntimeError"]))
    assert result["measurements"]["face"] == "FAILED"
    assert result["measurements"]["body"] == "FAILED"
    assert result["state"] == "FAILED"


def test_detection_only_unknown_and_no_manual_mutation():
    r=record(eyes="UNKNOWN", faces=[{"face_id":"f","validity":"UNKNOWN","measurement":"DETECTION_ONLY"}])
    before=deepcopy(vars(r))
    assert validate_observation(r)["measurements"]["face"] == "UNKNOWN"
    assert vars(r)==before and r.decision.override is True
