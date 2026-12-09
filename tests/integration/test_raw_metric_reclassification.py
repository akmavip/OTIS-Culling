"""CM10: threshold changes must reclassify measured evidence, never decode."""
from copy import deepcopy
from pathlib import Path
import cv2
import numpy as np
from PIL import Image
import pytest
from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis, analyze_folder
from otis_culling.workflows.reclassify import CachedReclassifier

def _face_record():
    asset=PhotoAsset("test",Path("test.jpg"),Path("."),"test.jpg")
    record=PhotoAnalysis(asset,PhotoDecision("test"))
    record.face_evidence={
        "schema_version":"face-observations-v1", "model_sha256":"a"*64,
        "preprocess_version":"mediapipe-rgb-upright-v1",
        "review_only":True, "face_count":2,
        "face_observations":[
            {"face_id":"face-0","ear":0.10,"squint":0.0,"blink_score":0.4,
             "pitch":0.0,"validity":"VALID","normalized_face_blur":0.050},
            {"face_id":"face-1","ear":0.20,"squint":0.0,"blink_score":0.0,
             "pitch":0.0,"validity":"VALID","normalized_face_blur":0.049},
        ],
    }
    return record

def test_face_threshold_cycle_recomputes_raw_metrics_and_keeps_manual_choice(monkeypatch):
    def forbidden(*a,**k):
        raise AssertionError("threshold-only change decoded image or loaded model")
    monkeypatch.setattr("otis_culling.engine.load_rgb",forbidden)
    monkeypatch.setattr("otis_culling.face.LocalFaceAnalyzer._ensure",forbidden)
    original=_face_record()
    original.decision.set_manual(False)
    first=CachedReclassifier().reclassify([original],CullingSettings(
        blur_sensitivity=0,eye_sensitivity=0,duplicate_sensitivity=0))[0]
    assert first.eye_status=="UNKNOWN"
    assert not {"BLUR","EYES_CLOSED"} & first.decision.issues
    middle=CachedReclassifier().reclassify([first],CullingSettings(
        blur_sensitivity=67,eye_sensitivity=67,duplicate_sensitivity=0))[0]
    assert middle.eye_status=="CLOSED"
    assert {"BLUR","EYES_CLOSED"} <= middle.decision.issues
    assert middle.decision.auto_keep is True
    assert middle.decision.override is False
    low=CachedReclassifier().reclassify([middle],CullingSettings(
        blur_sensitivity=33,eye_sensitivity=33,duplicate_sensitivity=0))[0]
    assert low.eye_status=="OPEN"
    assert not {"BLUR","EYES_CLOSED"} & low.decision.issues
    assert low.face_evidence["face_observations"]==original.face_evidence["face_observations"]
    assert low.decision.override is False
    assert low.decision.revision==original.decision.revision

def test_global_and_dark_warning_can_be_reenabled_from_cache_without_decode(tmp_path,monkeypatch):
    rng=np.random.default_rng(20261121)
    coarse=rng.integers(20,235,size=(12,18),dtype=np.uint8)
    pattern=cv2.resize(coarse,(384,256),interpolation=cv2.INTER_NEAREST)
    rgb=cv2.GaussianBlur(np.stack([pattern]*3,axis=-1),(0,0),sigmaX=9)
    Image.fromarray(rgb).save(tmp_path/"soft.png")
    Image.new("RGB",(384,256),(5,5,5)).save(tmp_path/"dark.png")
    initial=analyze_folder(tmp_path,CullingSettings(
        blur_sensitivity=0,eye_sensitivity=0,duplicate_sensitivity=0,
        dark_warning_enabled=False))
    def forbidden(*a,**k):
        raise AssertionError("cached reclassification decoded source")
    monkeypatch.setattr("otis_culling.engine.load_rgb",forbidden)
    result=CachedReclassifier().reclassify(initial,CullingSettings(
        blur_sensitivity=67,eye_sensitivity=0,duplicate_sensitivity=0,
        dark_warning_enabled=True))
    by_name={r.asset.path.name:r for r in result}
    assert "BLUR_SUSPECTED_GLOBAL" in by_name["soft.png"].decision.issues
    assert "DARK_IMAGE" in by_name["dark.png"].decision.issues
    assert all(r.decision.auto_keep for r in result)
    disabled=CachedReclassifier().reclassify(result,CullingSettings(
        blur_sensitivity=0,eye_sensitivity=0,duplicate_sensitivity=0,
        dark_warning_enabled=False))
    assert all(not {"BLUR_SUSPECTED_GLOBAL","DARK_IMAGE"} & r.decision.issues
               for r in disabled)
    from otis_culling.storage.session_catalog import SessionCatalog
    catalog=SessionCatalog(tmp_path/"catalog.sqlite3")
    entry=catalog.record_run(tmp_path,None,source_mode="JPG_ONLY",records=result)
    restored=catalog.load_run(entry.run_id)
    assert [r.quality_evidence for r in restored]==[
        r.quality_evidence for r in sorted(result,key=lambda r:r.asset.asset_id)]
    catalog.connection.close()

@pytest.mark.parametrize("changed",["model_sha256","preprocess_version","source_fingerprints"])
def test_cache_identity_change_abstains_until_reanalysis(changed):
    from otis_culling.workflows.reclassify import EvidenceContext
    record=_face_record()
    record.source_fingerprints={"test.jpg":{"sha256":"b"*64,"size_bytes":2,"mtime_ns":1}}
    expected={
        "model_sha256":"a"*64,
        "preprocess_version":"mediapipe-rgb-upright-v1",
        "source_fingerprints":deepcopy(record.source_fingerprints),
    }
    if changed=="source_fingerprints":
        expected[changed]["test.jpg"]["sha256"]="c"*64
    else:
        expected[changed]="different"
    result=CachedReclassifier().reclassify(
        [record],CullingSettings(duplicate_sensitivity=0),
        contexts={"test":EvidenceContext(**expected)}
    )[0]
    assert result.eye_status=="UNKNOWN"
    assert not {"BLUR","EYES_CLOSED"} & result.decision.issues
    assert "METRICS_CACHE_STALE_REANALYZE" in result.diagnostics
    assert result.decision.auto_keep is True
