from otis_culling.desktop.review_filters import (HIDDEN_CODES, LABELS, SIGN_ALIASES, canonical,
                                                gallery_tags, tags)
from v3_records import photo


def _policy(record, action, winning):
    record.quality_evidence["policy_result"] = dict(action=action, winning=winning, rules=[],
                                                    positive_signs=["SHARP_SUBJECT"],
                                                    moment_action="keep", duplicate_action="reject")


def test_new_labels_present_and_merged():
    for code, text in {"MOTION_BLUR": "Mờ / rung", "EDGE_INTRUDER": "Có người/tay lọt khung",
                       "TURNED_AWAY": "Có người quay lưng / quay ngang",
                       "SUSPECT_REJECT": "App tự bỏ vì nghi lỗi mắt", "SUSPECT_REVIEW": "Nghi lỗi · cần xem",
                       "SUSPECT_OUTSIDE_QUOTA": "Nghi ngờ ngoài hạn mức", "MERGE_SOURCE": "Nguồn ghép",
                       "POSED_CLOSED_EYES": "Nhắm mắt tạo dáng", "SIMILAR_REVIEW": "Cần chọn 1 trong nhóm",
                       "SAME_MOMENT": "Trùng", "POSSIBLE_OUTSIDER": "Có người/tay lọt khung"}.items():
        assert LABELS[code] == text
    assert canonical("SAME_MOMENT") == "DUPLICATE" and canonical("MOTION_BLUR") == "BLUR"
    assert {"NO_ISSUE", "EYE_UNCERTAIN", "FACE_NOT_VISIBLE", "SHARP_SUBJECT"} <= HIDDEN_CODES


def test_keep_card_has_no_tag_and_reject_card_one_reason(tmp_path):
    keep = photo(tmp_path, "k.jpg", issues=["EYE_UNCERTAIN", "HEAD_DOWN_EYE"])
    _policy(keep, "keep", "NO_ISSUE")
    assert gallery_tags(keep) == set()
    assert not tags(keep) & HIDDEN_CODES
    bad = photo(tmp_path, "b.jpg", issues=["EYES_CLOSED", "BLUR_SUSPECTED_GLOBAL"])
    _policy(bad, "reject", "EYES_CLOSED")
    assert gallery_tags(bad) == {"EYES_CLOSED"}
    assert "BLUR" in tags(bad) and "BLUR_SUSPECTED_GLOBAL" not in tags(bad)
