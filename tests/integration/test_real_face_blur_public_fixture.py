"""CM07/08 public-domain human face integration (research-only, no automatic reject).

This is one independently sourced photograph and one Gaussian-blurred
derivative; it validates end-to-end inference mechanics, NOT population
accuracy, closed-eye recall or source-app parity.
"""
from hashlib import sha256
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from otis_culling.core import CullingSettings
from otis_culling.engine import analyze_folder
from otis_culling.face import LocalFaceAnalyzer, default_model_paths


PUBLIC_FIXTURE=Path(__file__).resolve().parents[2] / (
    ".superpowers/research_public_fixtures/nasa_astronaut.png"
)


@pytest.mark.skipif(not PUBLIC_FIXTURE.is_file(),
                    reason="Optional public-domain face fixture unavailable")
def test_legal_local_research_face_blur_detects_real_person_and_never_auto_reject(tmp_path,monkeypatch):
    monkeypatch.setenv("OTIS_CULLING_ENABLE_FACE_RESEARCH","1")
    model,_=default_model_paths()
    if model is None:
        pytest.skip("Official pinned local face research opt-in not enabled")
    rgb=np.asarray(Image.open(PUBLIC_FIXTURE).convert("RGB"),dtype=np.uint8)
    source=tmp_path/"images"
    source.mkdir()
    clean=source/"clean.jpg"
    soft=source/"blurred.jpg"
    Image.fromarray(rgb).save(clean,quality=95)
    Image.fromarray(cv2.GaussianBlur(rgb,(0,0),sigmaX=2)).save(soft,quality=95)
    prior={path.name:sha256(path.read_bytes()).hexdigest() for path in (clean,soft)}
    isolated_settings=CullingSettings(duplicate_sensitivity=0)
    analyzer=LocalFaceAnalyzer(model,None,isolated_settings)
    analyzer.review_only=True
    analyzer.model_diagnostic="OFFICIAL_MODEL_RESEARCH_ONLY_NOT_FOR_REDISTRIBUTION"
    try:
        results=analyze_folder(source,isolated_settings,face_analyzer=analyzer)
        assert len(results)==2
        by_name={record.asset.path.name:record for record in results}
        assert by_name["clean.jpg"].face_count>=1
        assert by_name["clean.jpg"].eye_status=="OPEN"
        assert by_name["clean.jpg"].face_regions
        assert "BLUR" not in by_name["clean.jpg"].decision.issues
        assert by_name["blurred.jpg"].face_count>=1
        assert "BLUR" in by_name["blurred.jpg"].decision.issues
        assert by_name["blurred.jpg"].decision.is_kept, "Review-only must not auto-reject"
        assert "MODEL_REVIEW_ONLY_NO_AUTO_REJECT" in by_name["blurred.jpg"].diagnostics
        assert sha256(clean.read_bytes()).hexdigest()==prior["clean.jpg"]
        assert sha256(soft.read_bytes()).hexdigest()==prior["blurred.jpg"]
    finally:
        analyzer.close()
