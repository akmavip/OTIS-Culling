"""CM08: verified provider is not the same as false-reject accuracy benchmark."""
from PIL import Image
from otis_culling.core import CullingSettings
from otis_culling.engine import analyze_folder


class ReviewOnlyStub:
    review_only=True
    def analyze(self,rgb):
        return {"eye_status":"CLOSED","issues":["EYES_CLOSED","BLUR"],
                "face_count":1,"face_regions":[(0.1,0.1,0.7,0.6)]}


def test_model_signals_are_visible_without_auto_reject(tmp_path):
    Image.new("RGB",(120,100),(90,60,30)).save(tmp_path/"portrait.jpg")
    result=analyze_folder(tmp_path,CullingSettings(),face_analyzer=ReviewOnlyStub())[0]
    assert "EYES_CLOSED" in result.decision.issues
    assert "BLUR" in result.decision.issues
    assert result.decision.is_kept
    assert "MODEL_REVIEW_ONLY_NO_AUTO_REJECT" in result.diagnostics
