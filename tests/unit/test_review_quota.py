from otis_culling.core import disposition
from otis_culling.culling.decision_policy import evaluate
from otis_culling.culling.review_quota import apply_review_quota, photo_risk
from v3_records import face, photo, settings

HIGH = dict(left_blink_score=.8, right_blink_score=.9, eye_blink_left=.6, eye_blink_right=.7,
            open_ear_baseline=.30, left_ear=.15, right_ear=.16)


def _row(tmp_path, name, **values):
    record = photo(tmp_path, name)
    record.face_evidence["face_observations"] = [face(**values)]
    record.quality_evidence["subject_context"] = {"face_ids": ["face-0"]}
    return record


def test_bands_follow_risk_and_capacity(tmp_path):
    opts = settings("automatic", review_quota_percent=10)
    high = _row(tmp_path, "high.jpg", **HIGH)
    mid = _row(tmp_path, "mid.jpg", left_blink_score=.8, right_blink_score=.9)
    low1 = _row(tmp_path, "low1.jpg", head_direction="SIDE")
    low2 = _row(tmp_path, "low2.jpg", face_width_px=60)
    clean = [_row(tmp_path, f"c{i}.jpg") for i in range(16)]
    rows = [high, mid, low1, low2, *clean]
    assert [photo_risk(r, opts) for r in (high, mid, low1, low2)] == [80, 40, 15, 10]
    for r in rows:
        evaluate(r, opts)
    apply_review_quota(rows, opts)
    assert disposition(high) == "reject" and high.quality_evidence["policy_result"]["winning"] == "SUSPECT_REJECT"
    assert disposition(mid) == "review" and disposition(low1) == "review"
    assert disposition(low2) == "keep"
    assert "SUSPECT_OUTSIDE_QUOTA" in low2.quality_evidence["policy_result"]["positive_signs"]
    assert all(disposition(r) == "keep" for r in clean)


def test_manual_choice_and_posed_eyes_are_never_banded(tmp_path):
    opts = settings("automatic")
    manual = _row(tmp_path, "m.jpg", **HIGH)
    manual.decision.set_manual(True)
    posed = _row(tmp_path, "p.jpg", posed_closed=True, **HIGH)
    for r in (manual, posed):
        evaluate(r, opts)
    apply_review_quota([manual, posed], opts)
    assert disposition(manual) == "keep" and "review_quota" not in manual.quality_evidence
    assert disposition(posed) == "keep" and "review_quota" not in posed.quality_evidence


def test_quota_ignores_records_without_new_fields(tmp_path):
    opts = settings("automatic")
    old = photo(tmp_path, "old.jpg")
    old.face_evidence["face_observations"] = [{"face_id": "face-0", "face_region": [.1, .1, .1, .1]}]
    evaluate(old, opts)
    apply_review_quota([old], opts)
    assert disposition(old) == "keep"
