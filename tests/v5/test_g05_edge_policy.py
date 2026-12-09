"""G5 authority: edge evidence, uncertainty, protected manual decisions."""
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"unit"))
from v3_records import face, photo, settings
from otis_culling.core import disposition
from otis_culling.culling.decision_policy import evaluate
from otis_culling.culling.review_quota import apply_review_quota, photo_risk, review_priority
from otis_culling.models.scene_subjects import analyze_scene_subjects
from otis_culling.models.edge_evidence import confirmed_intruder


def intruder(tmp_path, name="edge.jpg", *, confirmed=True):
    r=photo(tmp_path,name)
    r.face_evidence["face_observations"]=[face(face_id="main",face_region=[.43,.22,.08,.11])]
    body={"region":[.9,.32,.1,.62],"face_index":None,
          "edge_landmarks":[{"index":14,"point":[1.02,.55],"visibility":.9,"presence":.9}] if confirmed else []}
    r.quality_evidence["variant_observation"]={"status":"MEASURED","people":[{"region":[.32,.18,.35,.8],"face_index":0},body]}
    return r


def test_confirmed_edge_wins_review_and_rep(tmp_path):
    r=intruder(tmp_path)
    cfg=settings("standard")
    analyze_scene_subjects([r],cfg)
    assert confirmed_intruder(r,cfg)
    r.decision.issues.add("SIMILAR_REVIEW")
    r.quality_evidence["burst_v3"]={"state":"MOMENT","representative_id":r.asset.asset_id,"review_conflict":"ambiguous"}
    r.decision.auto_keep=True
    evaluate(r,cfg)
    assert disposition(r)=="reject"
    assert r.quality_evidence["policy_result"]["final_reason"]=="EDGE_INTRUDER"
    r.decision.override=True
    evaluate(r,cfg)
    assert disposition(r)=="keep"


def test_suspect_edge_adds_priority_not_reject_risk(tmp_path):
    r=intruder(tmp_path,confirmed=False)
    cfg=settings("automatic")
    analyze_scene_subjects([r],cfg)
    f=r.face_evidence["face_observations"][0]
    f.update(left_blink_score=.8,right_blink_score=.9,eye_blink_left=.6,eye_blink_right=.7)
    assert not confirmed_intruder(r,cfg)
    assert photo_risk(r,cfg)==55
    assert review_priority(r,cfg)==85
    evaluate(r,cfg)
    apply_review_quota([r],cfg)
    assert disposition(r)!="reject"


def test_legacy_edge_claim_cannot_reject(tmp_path):
    r=photo(tmp_path,"legacy.jpg",issues=["EDGE_INTRUDER"])
    r.quality_evidence["edge_regions"]=[{"region":"body","status":"CONFIRMED","box":[.9,0,.1,1]}]
    evaluate(r,settings("standard"))
    assert disposition(r)=="keep"


def test_cautious_unknown_real_subject_but_not_object_or_back(tmp_path):
    cfg=settings("cautious")
    r=photo(tmp_path,"person.jpg")
    r.face_evidence.update(eye_status="NO_FACE",face_observations=[])
    r.quality_evidence["variant_observation"]={"status":"MEASURED","people":[{"region":[.3,.2,.4,.7],"orientation":"UNKNOWN","face_index":None}]}
    analyze_scene_subjects([r],cfg)
    evaluate(r,cfg)
    assert disposition(r)=="review"
    assert any(x["code"]=="EVIDENCE_UNKNOWN" and x["action"]=="review" for x in r.quality_evidence["policy_result"]["rules"])
    r.quality_evidence["variant_observation"]["people"][0]["orientation"]="BACK_SUPPORTED"
    analyze_scene_subjects([r],cfg)
    evaluate(r,cfg)
    assert not any(x["code"]=="EVIDENCE_UNKNOWN" for x in r.quality_evidence["policy_result"]["rules"])
    r.quality_evidence["variant_observation"]["people"]=[]
    r.quality_evidence["raw_evidence_v5"]={"state":"NOT_APPLICABLE","measurements":{"face":"NOT_APPLICABLE","body":"NOT_APPLICABLE"}}
    analyze_scene_subjects([r],cfg)
    evaluate(r,cfg)
    assert disposition(r)=="keep"


def test_required_model_error_not_capped(tmp_path):
    r=photo(tmp_path,"failed.jpg")
    r.quality_evidence["raw_evidence_v5"]={"state":"FAILED","measurements":{"face":"FAILED"}}
    cfg=settings("standard")
    evaluate(r,cfg)
    apply_review_quota([r],cfg)
    assert disposition(r)=="technical"


def test_representative_safety_before_rank_and_all_bad(tmp_path):
    from otis_culling.culling.scenes import resolve_set
    from otis_culling.culling.ranker import rank_group
    cfg=settings("standard")
    dirty=intruder(tmp_path,"a.jpg")
    clean=photo(tmp_path,"b.jpg")
    clean.face_evidence["face_observations"]=[face(face_id="main")]
    for r in (dirty,clean):
        analyze_scene_subjects([r],cfg)
        evaluate(r,cfg)
        r.quality_evidence["burst_v3"]={"state":"CONFIRMED","set_id":"set",
            "original_auto_keep":True,"display_name":r.asset.path.name,
            "representative_eligible":r.quality_evidence["policy_result"]["action"]=="keep"}
        r.decision.auto_keep=True
    dirty.face_evidence["face_observations"][0]["normalized_face_blur"]=.9
    # Eligibility beats even a better sharpness/expression metric.
    assert rank_group([dirty,clean],cfg)[0].asset_id==clean.asset.asset_id
    dirty.decision.machine_rank=1
    clean.decision.machine_rank=2
    resolve_set([dirty,clean])
    assert dirty.quality_evidence["burst_v3"]["representative_id"]==clean.asset.asset_id
    assert disposition(dirty)=="reject"
    clean.quality_evidence["raw_evidence_v5"]={"state":"FAILED"}
    evaluate(clean,cfg)
    # Even a manual keep cannot create an unsafe technical representative.
    clean.decision.override=True
    resolve_set([dirty,clean])
    assert dirty.quality_evidence["burst_v3"]["representative_id"] is None
    assert disposition(clean)=="technical"


def test_two_explicit_manual_keeps_remain_visible(tmp_path):
    from otis_culling.culling.scenes import resolve_set
    from otis_culling.core import visible_override
    cfg=settings("standard")
    rows=[photo(tmp_path,name) for name in ("a.jpg","b.jpg")]
    for r in rows:
        r.decision.override=True
        evaluate(r,cfg)
        r.quality_evidence["burst_v3"]={"state":"CONFIRMED","set_id":"set",
            "original_auto_keep":True,"display_name":r.asset.path.name,
            "representative_eligible":True}
    resolve_set(rows)
    assert all(disposition(r)=="keep" and visible_override(r) is True for r in rows)
    assert all(not r.quality_evidence["burst_v3"]["single_clean_pick"] for r in rows)


def test_persistent_central_participant_not_displaced_by_transient_cut_face(tmp_path):
    import numpy as np
    cfg=settings("standard")
    rows=[]
    for i, x in enumerate((.946,.897)):
        r=photo(tmp_path,f"track-{i}.jpg",t=100+i)
        main=face(face_id="central",face_region=[.494,.394,.028,.048],face_width_px=100,
                  face_signature=np.random.default_rng(11).integers(15,230,108).tolist(),
                  visibility_measured={"left_eye":"CLEAR","right_eye":"CLEAR","nose":"CLEAR","mouth":"CLEAR"})
        edge=face(face_id="edge",face_region=[x,.369,.053,.121],face_width_px=85,
                  validity="UNKNOWN",measurement="DETECTION_ONLY",normalized_face_blur=None)
        r.face_evidence["face_observations"]=[main,edge]
        r.quality_evidence["variant_observation"]={"status":"MEASURED","people":[]}
        rows.append(r)
    analyze_scene_subjects(rows,cfg)
    assert all(r.quality_evidence["subject_context"]["face_ids"]==["central"] for r in rows)
    assert confirmed_intruder(rows[0],cfg)
    evaluate(rows[0],cfg)
    assert disposition(rows[0])=="reject"
    # Explicit nomination or the only visible person is not an outsider.
    rows[0].quality_evidence["subject_policy"]={"roles":{"edge":"PINNED"}}
    analyze_scene_subjects(rows,cfg)
    assert "edge" in rows[0].quality_evidence["subject_context"]["face_ids"]
    assert not confirmed_intruder(rows[0],cfg)


def test_confirmed_body_edge_precedes_independent_eye_rejection_and_quota(tmp_path):
    """Reproduce competing real rules without fabricating a CONFIRMED status."""
    r = intruder(tmp_path)
    cfg = settings("standard")
    r.face_evidence["face_observations"][0].update(
        left_ear=.06, right_ear=.06, left_blink_score=5., right_blink_score=5.,
        blink_score=5., eye_status="CLOSED",
        visibility_measured={"left_eye": "CLEAR", "right_eye": "CLEAR", "nose": "CLEAR", "mouth": "CLEAR"})
    analyze_scene_subjects([r], cfg)
    assert confirmed_intruder(r, cfg)
    r.decision.issues.add("EYES_CLOSED")
    evaluate(r, cfg)
    result = r.quality_evidence["policy_result"]
    rules = {entry["code"]: entry for entry in result["rules"]}
    assert rules["EYES_CLOSED"]["action"] == "reject"
    assert rules["EDGE_INTRUDER"]["action"] == "reject"
    assert disposition(r) == "reject"
    assert result["final_reason"] == "EDGE_INTRUDER"
    report = apply_review_quota([r], cfg)
    assert report["review_count"] == 0 and not report["conflict"]
    assert disposition(r) == "reject"
    assert r.quality_evidence["policy_result"]["final_reason"] == "EDGE_INTRUDER"


def test_edge_reason_is_readable_vietnamese(tmp_path):
    r = intruder(tmp_path)
    cfg = settings("standard")
    analyze_scene_subjects([r], cfg)
    assert confirmed_intruder(r, cfg)
    reason = r.quality_evidence["edge_regions"][0]["reason"]
    assert reason == "Người ngoài nhóm bị cắt tại mép khung, có bằng chứng độc lập."
