"""V10 targeted non-Qt contract witnesses; native identity/pose boundaries injected."""
from copy import deepcopy
from dataclasses import replace
import sqlite3
import json
import numpy as np
import pytest
from test_v9_shoot_r3 import fixtures, settings3
from test_v9_shoot_r21 import Identity, png
from v3_records import face
from otis_culling.core import CullingSettings, disposition
from otis_culling.otis_profiles import FACTORY, ProfileStore, snapshot_settings
from otis_culling.domain.settings import validate_decision_policy


def settings4(**changes):
    p=deepcopy(settings3(**changes).decision_policy)
    p["delivery_selector_version"]=4
    return snapshot_settings(CullingSettings(workflow_version=3),p)


def rows4(root,count=2):
    rows=fixtures(root,count)
    for r in rows:
        r.quality_evidence["policy_result"]["profile"]["delivery_selector_version"]=4
        r.quality_evidence["policy_result"]["profile"]["shoot_options"]["duo_cap"]=1
        r.quality_evidence["subject_context"]={"face_ids":["face-0"],"body_ids":["body-0"]}
    return rows


class V10Identity(Identity):
    def collect(self,record,*,requested_face_ids,**kw):
        return super().collect(record,requested_face_ids=requested_face_ids)


def test_v10_versioned_scope_and_legacy():
    with sqlite3.connect(":memory:") as db:
        s=ProfileStore(db,CullingSettings(),enable_shoot_v3=True)
        old=s.snapshot(FACTORY,"less_review")
        old["shoot_options"]["duo_cap"]=3
        s.save_factory_delivery(old)
        before=db.execute("select * from factory_shoot_options_v3").fetchall()
        current=s.snapshot(FACTORY,"less_review",selector_version=4)
        assert current["delivery_selector_version"]==4
        assert [current["shoot_options"][k] for k in ("solo_cap","duo_cap","group_cap","static_cap")]==[1,1,1,1]
        assert db.execute("select * from factory_shoot_options_v3").fetchall()==before
        current["shoot_options"]["duo_cap"]=2
        s.save_factory_delivery(current)
        assert s.snapshot(FACTORY,"less_review",selector_version=4)==current
        assert s.snapshot(FACTORY,"less_review",selector_version=3)==old
        for mode in ("automatic","cautious","standard"):
            assert "delivery_selector_version" not in s.snapshot(FACTORY,mode,selector_version=4)
        for invalid in (True,4.0,5):
            malformed=dict(current,delivery_selector_version=invalid)
            with pytest.raises(ValueError):
                validate_decision_policy(malformed)
        active=ProfileStore(db,CullingSettings(),enable_shoot_v4=True)
        assert active.snapshot(FACTORY,"less_review")["delivery_selector_version"]==4
        assert active.snapshot(FACTORY,"less_review",selector_version=3)==old
        malformed=dict(current,mode="automatic")
        with pytest.raises(ValueError):
            validate_decision_policy(malformed)


def test_bounded_unified_retrieval(tmp_path):
    from otis_culling.culling.lean_retrieval_v10 import retrieve
    rows=rows4(tmp_path,6)
    for i,r in enumerate(rows):
        r.asset.capture_clock=dict(r.asset.capture_clock,seconds=1800000000+i*65)
        r.quality_evidence["variant_observation"]["status"]="UNKNOWN"
    rows[0].asset.capture_clock=None
    rows[0].quality_evidence.setdefault("burst_v3",{})["scene_id"]="same"
    rows[-1].quality_evidence.setdefault("burst_v3",{})["scene_id"]="same"
    rows[0].phash=rows[-1].phash=bytes(32)
    result=retrieve(rows)
    assert result.pairs==retrieve(list(reversed(rows))).pairs
    assert tuple(sorted((rows[0].asset.asset_id,rows[-1].asset.asset_id))) in result.pairs
    assert len(result.pairs)<=5*len(rows)
    assert len(set(result.pairs))==len(result.pairs) and all(a<b for a,b in result.pairs)
    assert result.score_ops<= (64+5)*len(rows)
    assert len(result.deep_pairs)<=2*len(rows)
    from otis_culling.sources.fingerprints import FingerprintCancelled
    with pytest.raises(FingerprintCancelled):
        retrieve(rows,should_cancel=lambda:True)


def test_direct_pair_recovery_and_protection(tmp_path):
    from otis_culling.culling.lean_pair_v10 import LeanPairEvidence
    from otis_culling.models.lean_subject_v10 import observed_view
    a,b,c=rows4(tmp_path,3)
    b.quality_evidence["variant_observation"]["people"]=[]
    b.quality_evidence["subject_roles_v5"]["face-0"].update(role="SECONDARY",confidence="MEDIUM")
    assert observed_view(b).complete
    e=LeanPairEvidence((a,b,c),settings4(duo_cap=1),V10Identity(),budget=6)
    assert e.background_pair(a,b).state=="SAME_BACKGROUND"
    assert e.subject_pair(a,b).state=="COMPLETE_OBSERVED"
    assert e.editorial_pair(a,b).state=="ALTERNATIVE"
    c.thumbnail_png=png(np.zeros((320,450,3),np.uint8))
    assert e.background_pair(a,c).state!="SAME_BACKGROUND"
    b.quality_evidence["variant_observation"]["people"]=[{"face_index":None,"region":[.6,.5,.2,.3]}]
    e=LeanPairEvidence((a,b),settings4(),V10Identity(),budget=2)
    assert e.subject_pair(a,b).state!="COMPLETE_OBSERVED"
    b.quality_evidence["variant_observation"]["people"]=[]
    b.face_evidence["face_observations"][0]["significance"]="PICTURED"
    e=LeanPairEvidence((a,b),settings4(),V10Identity(),budget=2)
    assert e.editorial_pair(a,b).state!="ALTERNATIVE"
    b.face_evidence["face_observations"][0]["significance"]="SUBJECT"
    # Same roster and scene do not authorize a changed material foreground.
    from io import BytesIO
    from PIL import Image
    original=b.thumbnail_png
    im=np.asarray(Image.open(BytesIO(b.thumbnail_png)).convert("RGB")).copy()
    im[115:200,125:255]=0
    b.thumbnail_png=png(im)
    e=LeanPairEvidence((a,b),settings4(),V10Identity(),budget=2)
    assert e.editorial_pair(a,b).state!="ALTERNATIVE"
    b.thumbnail_png=original
    class Different(V10Identity):
        def collect(self,r,*,requested_face_ids,**kw):
            v=np.eye(128,dtype=np.float32)[int(r is b)]
            return {k:v for k in requested_face_ids}
    e=LeanPairEvidence((a,b),settings4(),Different(),budget=2)
    assert e.subject_pair(a,b).state!="COMPLETE_OBSERVED"
    # Actual affine geometry on a generated textured background, then a
    # cross-aspect crop. No identity or decision assumed from geometry alone.
    import cv2
    tex=cv2.GaussianBlur(np.asarray(Image.open(BytesIO(a.thumbnail_png)).convert("RGB")),(5,5),1.1)
    rng=np.random.default_rng(13)
    for _ in range(170):
        x,y=(int(v) for v in rng.integers((12,12),(438,308)))
        cv2.circle(tex,(x,y),int(rng.integers(3,12)),tuple(int(v) for v in rng.integers(0,256,3)),2)
    a.thumbnail_png=png(tex)
    m=cv2.getRotationMatrix2D((225,160),6.,1.06)
    b.thumbnail_png=png(cv2.warpAffine(tex,m,(450,320),borderMode=cv2.BORDER_REFLECT))
    e=LeanPairEvidence((a,b),settings4(),V10Identity(),budget=2)
    proof=e.background_pair(a,b)
    assert proof.state=="SAME_BACKGROUND",proof
    b.thumbnail_png=png(tex[:,65:385].copy())
    e=LeanPairEvidence((a,b),settings4(),V10Identity(),budget=2)
    proof=e.background_pair(a,b)
    assert proof.state=="SAME_BACKGROUND",proof


def test_atomic_direct_representative_and_export(tmp_path):
    from otis_culling.culling.delivery_context import apply_delivery_contexts,reconcile_delivery
    from otis_culling.desktop.review_filters import ReviewFilterIndex,eligible_keep_ids,select_export_records
    a,b,c=rows4(tmp_path,3)
    c.quality_evidence["policy_result"].update(action="reject",winning="BLUR")
    c.decision.auto_keep=False
    apply_delivery_contexts([a,b,c],settings4(duo_cap=1),V10Identity())
    assert [disposition(r) for r in (a,b,c)]==["reject","keep","reject"]
    p=a.quality_evidence["delivery_v9"]
    assert p["selector_version"]==4 and p["replacement_asset_id"]==b.asset.asset_id
    assert set(p["proof"]["witness_ids"])=={a.asset.asset_id,b.asset.asset_id}
    index=ReviewFilterIndex()
    for r in (a,b,c):index.update(r)
    assert eligible_keep_ids(index,())=={b.asset.asset_id}
    assert [r.asset.asset_id for r in select_export_records([a,b,c],keep=True,expected_keep_ids={b.asset.asset_id})]==[b.asset.asset_id]
    b.decision.override=False
    reconcile_delivery([a,b,c])
    assert disposition(a)=="keep"
    b.decision.override=None
    reconcile_delivery([a,b,c])
    assert disposition(a)=="reject"
    p["proof"]["direct_pairs"]=[]
    reconcile_delivery([a,b,c])
    assert disposition(a)=="keep"


def test_critical_base_equivalence_and_zero_review(tmp_path):
    from otis_culling.culling.decision_policy import evaluate
    from otis_culling.culling.shoot_selector_v2 import _base
    from otis_culling.culling.lean_selector_v10 import assert_zero_automatic_review
    from otis_culling.otis_profiles import factory_snapshot
    p3=settings3().decision_policy;p4=settings4().decision_policy
    assert p3["rules"]==p4["rules"] and p3["params"]==p4["params"]==factory_snapshot("less_review")["params"]
    for code in ("BLUR","MOTION_BLUR","DARK_IMAGE","TILT_WARNING","EYES_CLOSED","EDGE_INTRUDER","BLUR_SUSPECTED_GLOBAL"):
        a=rows4(tmp_path,1)[0]
        a.decision.issues.add(code)
        b=deepcopy(a)
        evaluate(a,settings3());evaluate(b,settings4())
        x,y=(r.quality_evidence["policy_result"] for r in (a,b))
        assert {k:v for k,v in x.items() if k!="profile"}=={k:v for k,v in y.items() if k!="profile"}
        assert _base(a)==_base(b)
    a=rows4(tmp_path,1)[0]
    assert_zero_automatic_review([a])
    a.quality_evidence["policy_result"].update(action="review",winning="UNEXPECTED")
    with pytest.raises(RuntimeError,match="V10_AUTOMATIC_REVIEW"):
        assert_zero_automatic_review([a])
    a.quality_evidence["merge_protected"]=True
    assert_zero_automatic_review([a])


def test_v10_trace_and_versioned_receipt(tmp_path):
    from otis_culling.diagnostics.shoot_trace_v3 import RunTraceV3
    path=tmp_path/"trace.jsonl"
    t=RunTraceV3("v10",1,path,selector_version=4,cap=20000)
    assert t.emit("V10_RETRIEVAL",("a","b"),source="LOCAL",state="QUEUED",reason="CANDIDATE",private_path="bad")
    t.observe_timing("ASSET_DONE",{"asset_id":"a","origin":"INFERENCE","elapsed_ms":4,"analysis_pass":"initial"})
    t.observe_timing("ASSET_DONE",{"asset_id":"a","origin":"REUSE","elapsed_ms":1,"analysis_pass":"final_verify"})
    t.summary()
    rows=[json.loads(s) for s in path.read_text(encoding="utf8").splitlines()]
    assert rows[0]["trace_version"]==4 and "private_path" not in rows[0]
    assert [r["analysis_pass"] for r in rows if r["event"]=="ASSET_STAGE_TIMING"]==["initial","final_verify"]
    assert rows[-1]["event"]=="V10_TRACE_SUMMARY"
