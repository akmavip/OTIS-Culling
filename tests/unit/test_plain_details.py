from otis_culling.desktop.issue_presentation import face_phrases, record_explanation_parts
from otis_culling.desktop.review_filters import DISPLAY_GROUPS, LABELS, MEANINGS
from v3_records import face, photo


def test_face_phrases_plain_words():
    assert face_phrases(face(eye_status="CLOSED"), .05) == ["Mắt nhắm"]
    assert face_phrases(face(eye_status="SQUINT_SMILE", smile=.8), .05) == ["Cười tít mắt"]
    narrow = face(open_ear_baseline=.30, left_ear=.15, right_ear=.16)
    assert "Mắt hơi nhỏ" in face_phrases(narrow, .05)
    assert "Mặt hơi mờ" in face_phrases(face(normalized_face_blur=.03), .05)
    talking = face(jaw_open=.5, smile=.1)
    assert "Đang nói" in face_phrases(talking, .05)


def test_explanation_split_and_glossary_complete(tmp_path):
    record = photo(tmp_path, "a.jpg", issues=["EYES_CLOSED"])
    record.face_evidence["face_observations"] = [face(eye_status="CLOSED")]
    record.quality_evidence["subject_context"] = {"face_ids": ["face-0"]}
    record.quality_evidence["policy_result"] = dict(action="reject", winning="EYES_CLOSED", rules=[],
                                                    positive_signs=[], moment_action="keep", duplicate_action="reject")
    plain, technical = record_explanation_parts(record)
    assert plain.splitlines()[0] == "Lỗi: Nhắm mắt"
    assert "Người 1: Mắt nhắm" in plain
    assert "BlinkCNN" not in plain and "BlinkCNN" in technical
    for codes in DISPLAY_GROUPS.values():
        for code in codes:
            assert code in LABELS and code in MEANINGS
