"""CM08: measured source ROIs project to displayed upright image."""
import pytest
from otis_culling.media.face_evidence import FaceRegion,project_roi


def test_fractional_upright_roi_to_display_and_no_invented_duplicate_roi():
    roi=FaceRegion("p","f1",(0.2,0.1,0.3,0.4))
    assert project_roi(roi,display_size=(500,300),offset=(10,20))==pytest.approx(
        (110.0,50.0,150.0,120.0)
    )
    assert project_roi(None,display_size=(500,300)) is None
