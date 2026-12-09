from otis_culling.desktop.review_order import first_ready_review
from v3_records import photo


def _policy(record, action):
    record.quality_evidence["policy_result"] = dict(action=action, winning="X", rules=[], positive_signs=[],
                                                    moment_action="keep", duplicate_action="reject")


def test_first_ready_review_skips_provisional_groups(tmp_path):
    early = photo(tmp_path, "a.jpg", t=10.0)
    _policy(early, "review")
    early.quality_evidence["burst_v3"] = {"state": "PROVISIONAL"}
    late = photo(tmp_path, "b.jpg", t=20.0)
    _policy(late, "review")
    keep = photo(tmp_path, "c.jpg", t=5.0)
    _policy(keep, "keep")
    assert first_ready_review([early, late, keep]) is late
    assert first_ready_review([keep]) is None
