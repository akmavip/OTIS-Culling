from copy import deepcopy
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"unit"))
from v3_records import face,photo,settings
from otis_culling.media.subject_quality import measure_subject_quality
from otis_culling.models.scene_subjects import analyze_scene_subjects


def record(tmp_path,faces,people=()):
    r=photo(tmp_path,"quality.jpg")
    r.face_evidence.update(face_observations=faces,eye_status="OPEN" if faces else "NO_FACE")
    r.quality_evidence["variant_observation"]={"status":"MEASURED","people":list(people)}
    return r


def test_every_selected_face_keeps_focus_not_largest_only(tmp_path):
    fs=[face(face_id="large",face_region=[.1,.2,.3,.3],face_width_px=300,normalized_face_blur=.2),
        face(face_id="small",face_region=[.5,.2,.15,.2],face_width_px=150,normalized_face_blur=.001)]
    r=record(tmp_path,fs)
    r.quality_evidence["subject_context"]={"face_ids":["large","small"],"body_ids":[]}
    out=measure_subject_quality(r)
    assert out["version"]==5
    assert out["selected_face_ids"]==["large","small"]
    assert out["subjects"]["large"]["focus"]["value"]==.2
    assert out["subjects"]["small"]["focus"]["value"]==.001
    assert out["subjects"]["small"]["focus"]["state"]=="VALID"


def test_role_reselection_preserves_raw_and_override(tmp_path):
    fs=[face(face_id="a",face_region=[0,0,.5,.5]),face(face_id="b",face_region=[.5,.5,.5,.5])]
    r=record(tmp_path,fs)
    rgb=np.full((400,400,3),100,np.uint8)
    rgb[:200,:200]=0
    rgb[200:,200:]=255
    r.quality_evidence["subject_context"]={"face_ids":["a"],"body_ids":[]}
    r.decision.override=True
    first=measure_subject_quality(r,rgb)
    raw=deepcopy(r.quality_evidence["subject_quality_raw_v5"])
    assert first["subjects"]["a"]["exposure"]["dark_fraction"]==1
    assert "b" not in first["subjects"]
    r.quality_evidence["subject_context"]["face_ids"]=["b"]
    second=measure_subject_quality(r)
    assert second["subjects"]["b"]["exposure"]["clipped_fraction"]==1
    assert r.quality_evidence["subject_quality_raw_v5"]==raw
    assert r.decision.override is True


def test_small_detection_body_only_and_valid_negative_are_not_defects(tmp_path):
    r=record(tmp_path,[face(face_id="tiny",validity="UNKNOWN",face_width_px=30,measurement="DETECTION_ONLY")],
             [{"region":[.4,.4,.3,.4],"face_index":None}])
    r.quality_evidence["subject_context"]={"face_ids":["tiny"],"body_ids":["body-0"]}
    out=measure_subject_quality(r,np.zeros((100,100,3),np.uint8))
    assert out["subjects"]["tiny"]["focus"]["state"]=="UNKNOWN"
    assert out["subjects"]["body-0"]["eyes"]["state"]=="UNKNOWN"
    n=record(tmp_path,[])
    n.quality_evidence["raw_evidence_v5"]={"state":"NOT_APPLICABLE","measurements":{"face":"NOT_APPLICABLE","body":"NOT_APPLICABLE"}}
    out=measure_subject_quality(n,np.zeros((100,100,3),np.uint8))
    assert out["subject_state"]=="NOT_APPLICABLE"
    assert out["object_quality"]["exposure"]["state"]=="VALID"
    assert out["object_quality"]["exposure"]["dark_fraction"]==1


def test_eye_exposure_and_obstruction_separate_from_eye_decision(tmp_path):
    f=face(face_id="f",face_region=[.1,.1,.5,.5],face_width_px=200,
           region_boxes={"left_eye":[.1,.1,.2,.1],"right_eye":[.4,.1,.2,.1]},
           visibility={"left_eye":"CLEAR","right_eye":"UNCERTAIN"},
           semantic_regions={"right_eye":{"state":"HAIR_OVERLAP"}})
    r=record(tmp_path,[f])
    r.quality_evidence["subject_context"]={"face_ids":["f"],"body_ids":[]}
    rgb=np.full((400,400,3),120,np.uint8)
    rgb[40:80,40:120]=255
    q=measure_subject_quality(r,rgb)["subjects"]["f"]
    assert q["regions"]["left_eye"]["clipped_fraction"]==1
    assert q["regions"]["right_eye"]["clipped_fraction"]==0
    assert q["occlusion"]["regions"]["right_eye"]=="HAIR_OVERLAP"
    assert q["eyes"]["state"]=="UNKNOWN"


def test_scene_refreshes_all_selected_quality_and_legacy_unchanged(tmp_path):
    fs=[face(face_id=str(i),face_region=[.08+.22*i,.3,.12,.18],
             normalized_face_blur=.001 if i==2 else .2) for i in range(4)]
    r=record(tmp_path,fs)
    r.workflow_version=3
    analyze_scene_subjects([r],settings())
    assert set(r.quality_evidence["subject_quality_v5"]["selected_face_ids"])=={str(i) for i in range(4)}
    assert r.quality_evidence["subject_quality_v5"]["subjects"]["2"]["focus"]["value"]==.001
    old=record(tmp_path,[])
    old.workflow_version=2
    from otis_culling.core import CullingSettings
    analyze_scene_subjects([old],CullingSettings(workflow_version=2))
    assert "subject_quality_v5" not in old.quality_evidence

def test_secondary_blur_reviews_with_exact_face_roi(tmp_path):
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.core import disposition
    main=face(face_id="main",face_region=[.30,.2,.2,.25],face_width_px=240)
    secondary=face(face_id="secondary",face_region=[.54,.24,.14,.20],
                   face_width_px=140,normalized_face_blur=.005)
    r=record(tmp_path,[main,secondary],[{"region":[.23,.22,.33,.65],"face_index":0}])
    cfg=settings()
    analyze_scene_subjects([r],cfg)
    evaluate(r,cfg)
    assert r.quality_evidence["subject_roles_v5"]["secondary"]["role"]=="SECONDARY"
    assert "BLUR" in r.decision.issues
    assert disposition(r)=="review"
    assert r.quality_evidence["policy_result"]["subject_regions"]==[
        {"code":"BLUR","face_id":"secondary","box":secondary["face_region"]}]


def test_missing_member_does_not_mask_measured_primary(tmp_path):
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.core import disposition
    actor=face(face_id="main",normalized_face_blur=.005)
    r=record(tmp_path,[actor],[{"region":[.30,.20,.33,.65],"face_index":0},
                               {"region":[.63,.30,.30,.55],"face_index":None}])
    cfg=settings(subject_scope="all")
    analyze_scene_subjects([r],cfg)
    evaluate(r,cfg)
    assert r.quality_evidence["subject_context"]["unmeasured_body_ids"]==["body-1"]
    assert "BLUR" in r.decision.issues
    assert disposition(r)=="reject"
    assert r.quality_evidence["policy_result"]["subject_regions"]==[
        {"code":"BLUR","face_id":"main","box":actor["face_region"]}]


def test_modern_unmeasured_tiny_face_no_false_blur(tmp_path):
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.core import disposition
    r=record(tmp_path,[face(face_id="small",face_width_px=35,normalized_face_blur=.001,
                            validity="UNKNOWN",measurement="DETECTION_ONLY")])
    cfg=settings()
    analyze_scene_subjects([r],cfg)
    evaluate(r,cfg)
    assert "BLUR" not in r.decision.issues
    assert disposition(r)!="reject"

def test_quality_summary_role_roi_and_defect(tmp_path):
    from otis_culling.media.subject_quality import subject_quality_summary
    f=face(face_id="f",normalized_face_blur=.005)
    r=record(tmp_path,[f])
    cfg=settings()
    analyze_scene_subjects([r],cfg)
    q=subject_quality_summary(r,cfg)
    assert q["subjects"]["f"]["role"]=="PRIMARY"
    assert q["subjects"]["f"]["box"]==f["face_region"]
    assert q["subjects"]["f"]["defects"]==["BLUR"]
    r.quality_evidence["subject_context"]["face_ids"]=[]
    assert not subject_quality_summary(r,cfg)["subjects"]
