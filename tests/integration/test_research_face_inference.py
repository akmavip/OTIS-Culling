"""CM08: private official pinned model can be used ONLY for local review."""
import os
from pathlib import Path

import pytest
import numpy as np

from otis_culling.models.private_research import (
    validate_private_face_research, PRIVATE_RESEARCH_OPT_IN
)
from otis_culling.face import LocalFaceAnalyzer, default_model_paths


@pytest.mark.skipif(not os.environ.get("LOCALAPPDATA"),
                    reason="Windows app-private data unavailable")
def test_official_local_face_model_loads_without_unverified_license_claim(monkeypatch):
    monkeypatch.setenv("OTIS_CULLING_ENABLE_FACE_RESEARCH","1")
    home=Path(os.environ["LOCALAPPDATA"])
    model=home/"OTIS_CULLING"/"models"/"face_landmarker.task"
    if not model.is_file():
        pytest.skip("Official local model not installed")
    monkeypatch.delenv("OTIS_CULLING_FACE_LANDMARKER",raising=False)
    monkeypatch.delenv("OTIS_CULLING_BLINKCNN",raising=False)
    authorized=validate_private_face_research(
        model,model.parent/PRIVATE_RESEARCH_OPT_IN
    )
    assert authorized.allowed and not authorized.auto_reject_allowed
    assert default_model_paths()[0]==model
    analyzer=LocalFaceAnalyzer(model,None)
    analyzer.review_only=True
    try:
        # The test checks that the real task bundle loads; this synthetic
        # gray frame is NOT a face-detection accuracy benchmark.
        result=analyzer.analyze(np.full((256,256,3),127,dtype=np.uint8))
        assert analyzer._detector is not None,analyzer.error
        assert result["eye_status"] in ("NO_FACE","UNKNOWN")
        assert result.get("face_count",0)==0
    finally:
        analyzer.close()
