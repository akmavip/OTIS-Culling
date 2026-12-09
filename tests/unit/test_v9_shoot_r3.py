"""R3 bounded non-GUI witnesses; synthetic sources, native identity boundary stub."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import numpy as np
import pytest

from test_v9_shoot_r21 import records, Identity, png
from test_v9_shoot_r2 import row, opts, ids
from otis_culling.core import CullingSettings, disposition, valid_delivery_proof_v3
from otis_culling.domain.settings import validate_decision_policy
from otis_culling.otis_profiles import ProfileStore, FACTORY, snapshot_settings
from otis_culling.culling.shoot_background_v3 import BackgroundCache, EpisodeBudget, BackgroundProof, compare_background, SAME, DIFFERENT
from otis_culling.culling.shoot_context_v3 import build_background_contexts, build_subject_groups
from otis_culling.culling.shoot_selector_v3 import ShootEpisodeEvidenceV3, apply_shoot_selector_v3
from otis_culling.culling.shoot_selector_v2 import _valid
from otis_culling.culling.shoot_timeline_v2 import build_time_episodes
from otis_culling.culling.delivery_context import apply_delivery_contexts, reconcile_delivery
from otis_culling.models.shoot_subject_v3 import subject_view, compare_subject
from otis_culling.diagnostics.shoot_trace_v3 import RunTraceV3


def settings3(**changes):
    p=deepcopy(opts(**changes).decision_policy)
    p["delivery_selector_version"]=3
    return snapshot_settings(CullingSettings(workflow_version=3),p)


def fixtures(root,count=2):
    rows,texture=records(root,count)
    for i,r in enumerate(rows):
        r.quality_evidence["policy_result"]["profile"]["delivery_selector_version"]=3
        # Alter measured foreground inside the independent subject mask.
        im=texture.copy()
        im[60:100,48:70]=20+i*40
        r.thumbnail_png=png(im)
        r.quality_evidence["variant_observation"]["people"][0]["pose"]["13"]=[.3*i,0.]
        from base64 import b64encode
        r.quality_evidence["variant_observation"]["frame"]=b64encode(bytes([min(255,i*18)])*4096).decode("ascii")
    return rows


def test_versioned_route_and_frozen_episodes(tmp_path):
    with sqlite3.connect(":memory:") as db:
        s=ProfileStore(db,CullingSettings(),enable_shoot_v2=True)
        v2=s.snapshot(FACTORY,"less_review")
        v2["shoot_options"]["duo_cap"]=3
        s.save_factory_delivery(v2)
        before=db.execute("SELECT * FROM factory_shoot_options").fetchall()
        v3=s.snapshot(FACTORY,"less_review",selector_version=3)
        assert v3["delivery_selector_version"]==3 and v3["shoot_options"]==v2["shoot_options"]
        v3["shoot_options"]["solo_cap"]=2
        s.save_factory_delivery(v3)
        assert s.snapshot(FACTORY,"less_review")==v2
        assert db.execute("SELECT * FROM factory_shoot_options").fetchall()==before
        assert s.snapshot(FACTORY,"less_review",selector_version=3)==v3
        for mode in ("automatic","cautious","standard"):
            assert "delivery_selector_version" not in s.snapshot(FACTORY,mode,selector_version=3)
        custom=s.save(v2,"fixture custom",copy=True)
        assert "delivery_selector_version" not in s.snapshot(custom,"less_review",selector_version=3)
        for marker in (True,3.0,5):
            malformed=deepcopy(v3)
            malformed["delivery_selector_version"]=marker
            with pytest.raises(ValueError):
                validate_decision_policy(malformed)
    with sqlite3.connect(":memory:") as db:
        active=ProfileStore(db,CullingSettings(),enable_shoot_v2=True,enable_shoot_v3=True)
        assert active.snapshot(FACTORY,"less_review")["delivery_selector_version"]==3
        assert active.snapshot(FACTORY,"less_review",selector_version=2)["delivery_selector_version"]==2
        assert "delivery_selector_version" not in active.snapshot(FACTORY,"automatic")
    from otis_culling.diagnostics.delivery_patch import delivery_status
    from types import SimpleNamespace
    for version,label in ((1,"Phase 2"),(2,"R2"),(3,"R3")):
        record=SimpleNamespace(quality_evidence={"delivery_summary_v9":{
            "selector_version":version,"selected_contexts":1,"active_drops":2}})
        assert delivery_status([record]).startswith(label+":")
    rows=[row(tmp_path,f"{i}.jpg",t) for i,t in enumerate((0,30,61,62,62,70))]
    rows[-1].quality_evidence["variant_observation"]["status"]="UNKNOWN"
    valid={r.asset.asset_id for r in rows if _valid(r)}
    old=list(build_time_episodes(rows,opts().decision_policy["shoot_options"],valid))
    new=list(build_time_episodes(rows,settings3().decision_policy["shoot_options"],valid))
    assert [ids(x) for x in old]==[ids(x) for x in new]
    assert rows[-1].asset.asset_id not in {k for ep in new for k in ids(ep)}
    for name,expected in {
        "culling/shoot_selector_v2.py":"9EF3D0E399F58A23E22F04B3E2D219A6658CB1D845EF43DD8EC52DC29979C17B",
        "culling/shoot_timeline_v2.py":"EAC0A6906A57975F90B971F302AA6E2BBF76182269E43DB1589E0F889916EAFA",
        "sources/capture_timeline.py":"B214E388A755E0910E66EF4A39B6BD6BB028E8D7C413617601CF8888FB196F88",
    }.items():
        path=Path(__file__).resolve().parents[2]/"src/otis_culling"/name
        assert sha256(path.read_bytes()).hexdigest().upper()==expected


def test_masked_background_budget_and_lookahead(tmp_path):
    a,b,c=fixtures(tmp_path,3)
    cache=BackgroundCache()
    budget=EpisodeBudget(3)
    p=compare_background(a,b,cache,budget)
    assert p.state==SAME, p
    assert compare_background(b,a,cache,budget)==p
    assert len(cache.features)==2 and len(budget.orb_pairs)==1
    c.thumbnail_png=png(np.zeros((320,450,3),np.uint8))
    assert compare_background(a,c,cache,budget).state!=SAME
    class ContextEvidence:
        def background_pair(self,x,y):
            if {x.asset.asset_id,y.asset.asset_id}==set(ids((a,c))):
                return BackgroundProof(state=SAME)
            return BackgroundProof()
    contexts=list(build_background_contexts((a,b,c),ContextEvidence()))
    assert len(contexts)==1 and contexts[0].pending_ids==ids((b,))
    assert b.asset.asset_id not in contexts[0].anchor_ids
    class Boundary(ContextEvidence):
        def background_pair(self,x,y):
            return BackgroundProof(state=DIFFERENT) if y is b else super().background_pair(x,y)
    assert len(list(build_background_contexts((a,b,c),Boundary())))>1
    large=EpisodeBudget(64)
    assert large.pair_limit==256 and large.orb_limit==128
    assert large.membership_limit==76
    assert EpisodeBudget(3).membership_limit==2
    # Same textured scene after a modest affine change, moving foreground masked.
    import cv2
    from io import BytesIO
    from PIL import Image
    base=np.asarray(Image.open(BytesIO(a.thumbnail_png)).convert("RGB")).copy()
    base=cv2.GaussianBlur(base,(5,5),1.1)
    rng=np.random.default_rng(13)
    for i in range(170):
        x,y=(int(v) for v in rng.integers((12,12),(438,308)))
        cv2.circle(base,(x,y),int(rng.integers(3,12)),tuple(int(v) for v in rng.integers(0,256,3)),2)
    a.thumbnail_png=png(base)
    matrix=cv2.getRotationMatrix2D((225,160),6.,1.06)
    changed=cv2.warpAffine(base,matrix,(450,320),borderMode=cv2.BORDER_REFLECT)
    b.thumbnail_png=png(changed)
    b.face_count=2  # backdrop gate must not consult face count
    b.quality_evidence["effective_scene_intent"]="GROUP"
    p=compare_background(a,b,BackgroundCache(),EpisodeBudget(2))
    assert p.state==SAME, p
    assert p.route=="RELAXED" and p.measurements["inliers"]>=60
    for i in range(256):
        large.admit((0,i))
    assert not large.admit((1,999))


def test_observed_subject_groups_and_partial_guards(tmp_path):
    a,b,c=fixtures(tmp_path,3)
    b.face_evidence["face_observations"][0].update(head_direction="SIDE",eye_gaze="UNKNOWN")
    va,vb=subject_view(a),subject_view(b)
    assert va.complete and vb.complete
    eye=np.eye(128,dtype=np.float32)
    x,y={"face-0":eye[0]},{"face-0":eye[1]}
    p=compare_subject(va,vb,x,x)
    assert (p.state,p.count_state,p.physical_route)==("COMPLETE_OBSERVED","OBSERVED","UNKNOWN")
    assert compare_subject(va,vb,x,y).state=="UNKNOWN"
    c.quality_evidence["variant_observation"]["people"].append({"face_index":None,"region":[.5,.5,.2,.2]})
    assert not subject_view(c).complete
    assert compare_subject(va,subject_view(c),x,x).state=="PARTIAL"
    class Provider:
        def background_pair(self,a,b):
            return BackgroundProof(state=SAME)
        def subject_view(self,r):
            return subject_view(r)
        def subject_pair(self,a,b):
            return compare_subject(subject_view(a),subject_view(b),x,y)
    provider=Provider()
    bg=list(build_background_contexts((a,b,c),provider))[0]
    groups=list(build_subject_groups(bg,(a,b,c),provider))
    assert len(groups)==3 and groups[-1].pending_ids==ids((c,)) and not groups[-1].anchor_ids
    # An unresolved middle roster must not break a directly matched before/after.
    class Bridge(Provider):
        def subject_pair(self,a,b):
            return compare_subject(subject_view(a),subject_view(b),x,x)
    order=(a,c,b)
    bridge=Bridge()
    background=list(build_background_contexts(order,bridge))[0]
    groups=list(build_subject_groups(background,order,bridge))
    assert len(groups)==1 and groups[0].confirmed_ids==ids((a,b))
    assert groups[0].pending_ids==ids((c,)) and c.asset.asset_id not in groups[0].anchor_ids
    # Physical proof can use positive legacy nonrigid evidence for this pair,
    # without requiring it for observed membership.
    a,b=fixtures(tmp_path,2)
    for r in (a,b):
        r.face_evidence["face_observations"][0].update(head_direction="FRONT",visibility={"left_eye":"CLEAR","right_eye":"CLEAR","mouth":"CLEAR"})
    b.quality_evidence["variant_observation"]["people"][0]["pose"]["14"]=[.3,0.]
    ev=ShootEpisodeEvidenceV3((a,b),settings3(),Identity(),ids((a,b)))
    assert ev.background_pair(a,b).state==SAME
    assert ev.subject_pair(a,b).state=="COMPLETE_VERIFIED"


def test_editorial_real_adapter_and_content_protection(tmp_path):
    a,b=fixtures(tmp_path)
    identity=Identity()
    e=ShootEpisodeEvidenceV3((a,b),settings3(),identity,ids((a,b)))
    p=e.editorial_pair(a,b)
    assert p.state=="ALTERNATIVE",p
    from otis_culling.culling.shoot_evidence_v2 import _strict_frame
    assert not _strict_frame(a,b)
    apply_delivery_contexts((a,b),settings3(),identity)
    assert [disposition(r) for r in (a,b)]==["reject","keep"]
    for changes in ({"pose":{"11":[2.,0.]}},{"hands":{"left":{"shape":[1.,0.]}}}):
        original=deepcopy(b.quality_evidence["variant_observation"]["people"][0])
        b.quality_evidence["variant_observation"]["people"][0].update(changes)
        e=ShootEpisodeEvidenceV3((a,b),settings3(),Identity(),ids((a,b)))
        assert e.editorial_pair(a,b).state!="ALTERNATIVE"
        b.quality_evidence["variant_observation"]["people"][0]=original
    b.quality_evidence["edge_regions"]=[{"kind":"UNRESOLVED"}]
    assert ShootEpisodeEvidenceV3((a,b),settings3(),Identity(),ids((a,b))).editorial_pair(a,b).state!="ALTERNATIVE"
    b.quality_evidence.pop("edge_regions")
    b.quality_evidence["effective_scene_intent"]="REPORTAGE"
    apply_delivery_contexts((a,b),settings3(),Identity())
    assert disposition(a)==disposition(b)=="keep"
    cached=Identity()
    cached.cached_only=True
    apply_delivery_contexts((a,b),settings3(),cached)
    assert not cached.calls and disposition(a)=="keep"
    # A true face-only close-up can be compared without inventing pose.
    a,b=fixtures(tmp_path,2)
    for r in (a,b):
        r.face_evidence["face_observations"][0]["face_region"]=[.1,.15,.22,.25]
        r.quality_evidence["subject_context"]={"face_ids":["face-0"]}
        r.quality_evidence["variant_observation"]["people"]=[]
    ev=ShootEpisodeEvidenceV3((a,b),settings3(),Identity(),ids((a,b)))
    assert ev.editorial_pair(a,b).state=="ALTERNATIVE"
    b.face_evidence["face_observations"][0]["face_region"]=[.5,.15,.22,.25]
    assert ShootEpisodeEvidenceV3((a,b),settings3(),Identity(),ids((a,b))).editorial_pair(a,b).state!="ALTERNATIVE"
    a,b=fixtures(tmp_path,2)
    from io import BytesIO
    from PIL import Image
    import cv2
    im=np.asarray(Image.open(BytesIO(a.thumbnail_png)).convert("RGB"))
    b.thumbnail_png=png(cv2.warpAffine(im,np.float32([[1,0,35],[0,1,0]]),(450,320),borderMode=cv2.BORDER_REFLECT))
    ev=ShootEpisodeEvidenceV3((a,b),settings3(),Identity(),ids((a,b)))
    assert ev.background_pair(a,b).state==SAME
    assert ev.editorial_pair(a,b).state=="PROTECTED_DISTINCT"


def test_direct_proof_reconcile_and_exact_export(tmp_path):
    from otis_culling.desktop.review_filters import ReviewFilterIndex, eligible_keep_ids, select_export_records
    a,b=fixtures(tmp_path)
    rows=(a,b)
    apply_delivery_contexts(rows,settings3(),Identity())
    assert disposition(a)=="reject" and disposition(b)=="keep"
    info=a.quality_evidence["delivery_v9"]
    assert valid_delivery_proof_v3(a.asset.asset_id,info,"NO_CONFIRMED_DEFECT")
    index=ReviewFilterIndex()
    for r in rows:
        index.update(r)
    expected={b.asset.asset_id}
    assert eligible_keep_ids(index,())==expected
    assert set(ids(select_export_records(rows,keep=True,expected_keep_ids=expected)))==expected
    with pytest.raises(ValueError):
        select_export_records(rows,keep=True,expected_keep_ids={a.asset.asset_id})
    # History restores semantic evidence, not transient display thumbnails.
    from otis_culling.storage.session_catalog import SessionCatalog
    catalog=SessionCatalog(tmp_path/"isolated-history.db")
    try:
        entry=catalog.record_run(tmp_path,None,source_mode="JPG_PLUS_RAW",records=rows,settings=settings3())
        _,reopened,saved=catalog.load_run_snapshot(entry.run_id)
        assert saved.decision_policy["delivery_selector_version"]==3
        assert all(not r.thumbnail_png for r in reopened)
        for r in reopened:
            r.thumbnail_png=b"display-cache-not-analysis"
        reconcile_delivery(reopened)
        assert {r.asset.asset_id for r in reopened if disposition(r)=="keep"}==expected
    finally:
        catalog.close()
    b.decision.override=False
    reconcile_delivery(rows)
    assert disposition(a)=="keep"
    b.decision.override=None
    reconcile_delivery(rows)
    assert disposition(a)=="reject"
    info["proof"]["spare_ids"]=[b.asset.asset_id]
    reconcile_delivery(rows)
    assert disposition(a)=="keep"
    a.quality_evidence["delivery_v9"]=deepcopy(info)
    a.quality_evidence["delivery_v9"]["proof"]["spare_ids"]=[]
    reconcile_delivery(rows)
    assert disposition(a)=="reject"
    b.quality_evidence["variant_observation"]["people"][0]["pose"]["13"]=[.35,0.]
    reconcile_delivery(rows)
    assert disposition(a)=="keep"

    from otis_culling.sources.fingerprints import FingerprintCancelled
    fresh=fixtures(tmp_path,2)
    before=deepcopy([r.quality_evidence for r in fresh])
    with pytest.raises(FingerprintCancelled):
        apply_shoot_selector_v3(fresh,settings3(),Identity(),should_cancel=lambda:True)
    assert [r.quality_evidence for r in fresh]==before
    fresh[1].asset.path.write_bytes(b"stale source")
    apply_delivery_contexts(fresh,settings3(),Identity())
    assert all(disposition(r)=="keep" for r in fresh)
    # Legacy fallback and its rejected spare both need direct final proof.
    f,spare,peer=fixtures(tmp_path,3)
    fk,sk,pk=ids((f,spare,peer))
    f.decision.issues.add("EYES_CLOSED")
    f.decision.auto_keep=True
    f.quality_evidence["policy_result"].update(action="reject",winning="EYES_CLOSED",
        raw_winning="EYES_CLOSED",positive_signs=["SHARP_SUBJECT"],
        rules=[dict(code="EYES_CLOSED",action="reject",applies=True,sufficient=True,enabled=True)])
    f.quality_evidence["burst_v3"]=dict(set_id="fallback",representative_id=fk,state="CONFIRMED",
        representative_fallback=dict(version=1,set_id="fallback",representative_id=fk))
    spare.decision.auto_keep=False
    spare.quality_evidence["burst_v3"]=dict(set_id="fallback",representative_id=fk,
        state="CONFIRMED",single_clean_pick=True)
    assert disposition(f)=="keep" and disposition(spare)=="reject"
    group=(f,spare,peer)
    apply_delivery_contexts(group,settings3(),Identity())
    assert [disposition(r) for r in group]==["reject","reject","keep"]
    proof=f.quality_evidence["delivery_v9"]["proof"]
    assert proof["fallback_verified"] and proof["spare_ids"]==[sk]
    assert set(proof["witness_ids"])=={fk,sk,pk}
    peer.decision.override=False
    reconcile_delivery(group)
    assert disposition(f)=="keep" and spare.quality_evidence["delivery_v9"]["suspended"]
    peer.decision.override=None
    reconcile_delivery(group)
    assert disposition(f)=="reject"
    f.quality_evidence["delivery_v9"]["selector_version"]=2
    assert disposition(f)=="keep"


def test_linked_trace_budget_and_nonfatal_errors(tmp_path):
    file=tmp_path/"trace.jsonl"
    trace=RunTraceV3("trace-1",7,file,cap=4096)
    assert trace.pair_once("BACKGROUND_PAIR_EVIDENCE",("a","b"),episode_id="e",state=SAME,
                           measurements={"inliers":120,"raw_vector":[1.,2.],"path":"private"})
    assert not trace.pair_once("BACKGROUND_PAIR_EVIDENCE",("b","a"),episode_id="e",state=SAME)
    for i in range(80):
        trace.emit("SELECTION_DECISION",(str(i),),reason="NO_AUTHORIZED_DROP",base_action="keep",final_action="keep")
    trace.summary()
    assert file.stat().st_size<=4096
    data=[json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]
    assert all(r["trace_id"]=="trace-1" and r["generation"]==7 for r in data)
    assert data[0]["measurements"]=={"inliers":120}
    assert data[-1]["event"]=="R3_TRACE_SUMMARY" and data[-1]["omitted"]
    assert data[-1]["status"]=="TRACE_NOT_VERIFIED"
    assert all(r["event"]!="RUN_COMMITTED" for r in data)
    broken=RunTraceV3("trace-2",8,tmp_path/"missing"/"x.jsonl")
    assert not broken.emit("SELECTION_DECISION",("a",),reason="UNKNOWN")
    broken.summary()
    assert broken.errors>=1

    from otis_culling.diagnostics import timing
    source=fixtures(tmp_path,2)
    linked=tmp_path/"linked.jsonl"
    run=RunTraceV3("run-3",9,linked)
    with timing.run_log(linked),timing.run_shoot_trace(run):
        with timing.scoped_fields(asset_id=source[0].asset.asset_id,request_id="req-1"):
            timing.mark("FACE_PARENT_REQUEST",elapsed_ms=1.)
            timing.mark("ASSET_DECODE",elapsed_ms=2.)
            timing.mark("ASSET_DONE",origin="INFERENCE",status="OK",elapsed_ms=3.)
        run.resource_sample("START")
        run.model_health([{"name":"fixture","sha256":"a"*64,"provider":"CPU","status":"OK","path":"private"}])
        apply_delivery_contexts(source,settings3(),Identity())
        # The trace provider is reached through the real dispatcher.
        run.summary()
    events=[json.loads(line) for line in linked.read_text(encoding="utf-8").splitlines()]
    selection=[e for e in events if e["event"]=="SELECTION_DECISION"]
    assert len(selection)==2
    assert all(e["episode_id"] and e["group_id"] and e["content_unit_id"] for e in selection)
    dropped=next(e for e in selection if e["final_action"]=="reject")
    assert dropped["target_id"] and len(dropped["witness_ids"])==2
    assert any(e["event"]=="FACE_PARENT_REQUEST" and e["request_id"]=="req-1" for e in events)
    assert all(e["trace_id"]=="run-3" and e["generation"]==9 for e in events)
    assert not any(e["event"]=="RUN_COMMITTED" for e in events)
    assert any(e["event"]=="CONTEXT_TRANSITION" for e in events)
    assert any(e["event"]=="ROLE_EVIDENCE" for e in events)
    stage=next(e for e in events if e["event"]=="MODEL_STAGE_SUMMARY")
    assert stage["stage_counts"]["ASSET_DECODE"]==1
    assert "path" not in stage["models"][0]
    assert any(e["event"]=="ASSET_STAGE_TIMING" for e in events)
    assert any(e["event"]=="RESOURCE_SAMPLE" for e in events)
    # Zero-drop run must still map both rows and give a reason.
    hold=fixtures(tmp_path,2)
    hold[1].quality_evidence["effective_scene_intent"]="REPORTAGE"
    path=tmp_path/"hold.jsonl"
    t=RunTraceV3("hold",10,path)
    apply_shoot_selector_v3(hold,settings3(),Identity(),trace=t)
    t.summary()
    events=[json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    select=[e for e in events if e["event"]=="SELECTION_DECISION"]
    assert len(select)==2 and all(e["final_action"]=="keep" and e["reason"] for e in select)
