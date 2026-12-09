from otis_culling.engine import PhotoAnalysis
from v3_records import face, photo, settings


def test_helpers_build_v3_objects(tmp_path):
    record = photo(tmp_path, "x.jpg", issues=["BLUR"], t=10.5)
    assert isinstance(record, PhotoAnalysis)
    assert record.workflow_version == 3 and record.asset.captured_at == 10.5
    assert record.asset.timestamp_confidence == "EXIF" and record.decision.issues == {"BLUR"}
    f = face(smile=.7)
    assert f["validity"] == "VALID" and f["smile"] == .7 and f["face_width_px"] == 120
    s = settings("automatic", burst_gap_s=3.0)
    assert s.workflow_version == 3 and s.decision_policy["params"]["burst_gap_s"] == 3.0
