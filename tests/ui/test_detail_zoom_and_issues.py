"""CM11 issue visibility and grounded face ROI; no duplicate-only fake box."""
from otis_culling.desktop.issue_presentation import (
    ISSUE_ORDER,issue_badges,dominant_issue,measured_face_rectangles
)


def test_all_issue_labels_are_represented_with_priority():
    issues={"HEAD_DOWN_EYE","BLUR","EYES_CLOSED","DUPLICATE"}
    badges=issue_badges(issues)
    assert [item.code for item in badges]==[
        "DUPLICATE","BLUR","EYES_CLOSED","HEAD_DOWN_EYE"
    ]
    assert len({item.color for item in badges})==4
    assert dominant_issue(issues)=="DUPLICATE"


def test_duplicate_does_not_invent_face_rectangles():
    assert measured_face_rectangles(
        issues={"DUPLICATE"},face_regions=[],bounds=(10,20,200,100)
    )==()
    frames=measured_face_rectangles(
        issues={"EYES_CLOSED"},face_regions=[(0.25,0.1,0.5,0.6)],
        bounds=(10,20,200,100)
    )
    assert frames==((60.0,30.0,100.0,60.0),)
