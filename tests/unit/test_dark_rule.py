from otis_culling.core import disposition
from otis_culling.culling.decision_policy import evaluate
from v3_records import face, photo, settings


def _dark(record):
    record.quality_evidence["exposure"] = {"low_luma_fraction": .95, "luma_histogram": None}


def test_dark_rejected_unless_subject_face_lit(tmp_path):
    dark = photo(tmp_path, "a.jpg")
    _dark(dark)
    evaluate(dark, settings("automatic"))
    assert disposition(dark) == "reject" and "DARK_IMAGE" in dark.decision.issues
    lowkey = photo(tmp_path, "b.jpg")
    _dark(lowkey)
    lowkey.face_evidence["face_observations"] = [face(luma=.40)]
    lowkey.quality_evidence["subject_context"] = {"face_ids": ["face-0"]}
    evaluate(lowkey, settings("automatic"))
    assert disposition(lowkey) == "keep" and lowkey.quality_evidence["dark_measurement"]["lowkey_face"] is True


def test_old_session_without_exposure_is_not_flagged(tmp_path):
    old = photo(tmp_path, "c.jpg")
    evaluate(old, settings("automatic"))
    assert all(rule["code"] != "DARK_IMAGE" for rule in old.quality_evidence["policy_result"]["rules"])
