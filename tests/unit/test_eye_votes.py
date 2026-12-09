from otis_culling.culling.decision_policy import evaluate
from otis_culling.core import disposition
from otis_culling.models.eye_votes import closed_votes
from otis_culling.models.face_observations import scene_eye_status
from v3_records import face, photo, settings

CLOSED = dict(left_ear=.08, right_ear=.09, left_blink_score=2.0, right_blink_score=1.8,
              eye_blink_left=.8, eye_blink_right=.7)


def test_votes():
    assert closed_votes(face(**CLOSED)) == (3, 3)
    assert closed_votes(face(left_ear=.28, right_ear=.27, eye_blink_left=None, eye_blink_right=None)) == (0, 2)


def test_e1_closed_even_when_turned_27_degrees():
    f = face(**CLOSED, yaw=27.0, head_direction="SIDE")
    assert scene_eye_status(f, 67, .13) == "CLOSED" and f["closed_votes"] == 3


def test_smile_and_lookdown_exemptions():
    assert scene_eye_status(face(**CLOSED, smile=.7, cheek_squint=.5), 67, .13) == "SQUINT_SMILE"
    bowed = face(**CLOSED, smile=.6, pitch=25.0, pitch_baseline=2.0)
    assert scene_eye_status(bowed, 67, .13) == "SQUINT_SMILE"
    ring = face(left_ear=.07, right_ear=.08, left_blink_score=1.5, right_blink_score=1.4,
                eye_look_down=.7, pitch=18.0)
    assert scene_eye_status(ring, 67, .13) == "HEAD_DOWN"


def test_two_votes_reject_small_face(tmp_path):
    record = photo(tmp_path, "a.jpg", issues=["EYES_CLOSED"])
    record.face_evidence["face_observations"] = [face(**CLOSED, face_width_px=60)]
    record.face_evidence["review_only"] = True
    record.quality_evidence["subject_context"] = {"face_ids": ["face-0"]}
    evaluate(record, settings("automatic"))
    assert disposition(record) == "reject"
