"""R2 approved non-GUI witnesses. All records/files and role proofs are synthetic."""
from copy import deepcopy
from dataclasses import replace
from itertools import combinations
import ast
import json
import sqlite3
from pathlib import Path

import numpy as np
import pytest

from otis_culling.core import CullingSettings, disposition, policy_disposition
from otis_culling.domain.settings import SHOOT_DEFAULTS, validate_shoot_options, validate_decision_policy
from otis_culling.otis_profiles import FACTORY, ProfileStore, factory_snapshot, snapshot_settings, delivery_enabled
from otis_culling.models.shoot_roles_v2 import RoleProof, resolve_role_view
from otis_culling.models.shoot_roster_v2 import match_roster, build_roster_anchors
from otis_culling.culling.shoot_timeline_v2 import build_time_episodes
from otis_culling.culling.shoot_evidence_v2 import PairEvidence, BackgroundEvidence, EpisodePairCache, ShootEpisodeEvidence
from otis_culling.models.shoot_roster_v2 import RosterEvidence
from otis_culling.culling.shoot_context_v2 import build_shoot_contexts
from otis_culling.culling.shoot_selector_v2 import select_shoot_context, _metadata, REASON
from otis_culling.sources.fingerprints import capture_source_fingerprints, FingerprintCancelled
from v3_records import photo, face


def opts(**changes):
    policy=factory_snapshot("less_review")
    policy.update(delivery_selector_version=2,shoot_options=dict(SHOOT_DEFAULTS,**changes))
    policy["delivery_options"]["enabled"]=policy["shoot_options"]["enabled"]
    return snapshot_settings(CullingSettings(workflow_version=3),policy)


def row(root,name,stamp=0,*,focus=.30,eyes="OPEN",faces=1):
    item=photo(root,name,t=1_800_000_000+stamp)
    item.asset.capture_clock=dict(version=1,stream="a"*64,kind="LOCAL",
                                  seconds=1_800_000_000+stamp,sequence=stamp+1,confidence="SERIAL")
    item.source_fingerprints=capture_source_fingerprints((item.asset.path,))
    item.face_count=faces
    item.face_evidence["face_observations"]=[
        face(face_id=f"face-{i}",face_region=[.15+.20*i,.20,.10,.14],
             normalized_face_blur=focus,eye_status=eyes) for i in range(faces)]
    item.quality_evidence["variant_observation"]={"status":"MEASURED","version":1,
        "people":[{"face_index":i,"region":[.13+.20*i,.20,.15,.50],"pose":{}} for i in range(faces)]}
    p=opts().decision_policy
    # Frozen evaluator profile keys; rule outcome is an isolated synthetic
    # pre-selector result, not a claim about a real face/model.
    profile={k:p[k] for k in ("id","version","name","mode","policy_version",
        "less_review_policy_version","delivery_context_version","delivery_options","delivery_selector_version","shoot_options")}
    profile["variant_policy_version"]=0
    item.quality_evidence["policy_result"]=dict(profile=profile,action="keep",winning="NO_CONFIRMED_DEFECT",
                                               moment_action="reject",duplicate_action="reject")
    return item


def proof(kind="LIVE_PERSON",importance="PRIMARY",*,semantic=True,geometry=True,conflict=False):
    return RoleProof(kind,importance,semantic,geometry,("w1","w2"),conflict=conflict)


def view(item):
    return resolve_role_view(item,{f["face_id"]:proof() for f in item.face_evidence["face_observations"]})


def ids(items):
    return tuple(r.asset.asset_id for r in items)


def direct(a,b,*,route="LIVE",cap="solo_cap",content="SAME_SETUP_ALTERNATIVE"):
    return PairEvidence("DIRECT",RosterEvidence("DIRECT","VERIFIED",(("face-0","face-0"),)),
        BackgroundEvidence("DIRECT",True,"fixture"),content,
        "SAFE" if content=="SAME_SETUP_ALTERNATIVE" else "NONE",ids((a,b)),"fixture",True,route,cap)


class Evidence:
    """Synthetic verified provider driving the actual context/selection interfaces."""
    def __init__(self,rows,*,missing=(),distinct=(),views=None,cap="solo_cap",route="LIVE"):
        self.missing={frozenset(x) for x in missing}
        self.distinct={frozenset(x) for x in distinct}
        self.views=views or {r.asset.asset_id:view(r) for r in rows}
        self.cap=cap
        self.route=route
    def pair(self,a,b):
        key=frozenset(ids((a,b)))
        if key in self.missing:
            return PairEvidence(reason="UNKNOWN")
        return direct(a,b,route=self.route,cap=self.cap,
                      content="PROTECTED_DISTINCT" if key in self.distinct else "SAME_SETUP_ALTERNATIVE")
    def role_view(self,r):
        return self.views[r.asset.asset_id]
    def focal_quality(self,r):
        return {"detail":r.sharpness,"exposure_penalty":0}


def test_versioned_options_and_time_episodes(tmp_path,monkeypatch):
    editor=Path(__file__).resolve().parents[2]/"src/otis_culling/desktop/profile_editor.py"
    tree=ast.parse(editor.read_text(encoding="utf-8"))
    controller=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="ProfileController")
    call=next(n for n in ast.walk(controller) if isinstance(n,ast.Call) and
              isinstance(n.func,ast.Name) and n.func.id=="ProfileStore")
    assert any(k.arg=="enable_shoot_v2" and isinstance(k.value,ast.Constant) and k.value.value is True
               for k in call.keywords)
    before={m:factory_snapshot(m) for m in ("automatic","cautious","standard","less_review")}
    db=sqlite3.connect(":memory:")
    store=ProfileStore(db,CullingSettings(),migrate_v7_default=False)
    v1=store.snapshot(FACTORY,"less_review")
    v1["delivery_options"]["enabled"]=False
    store.save_factory_delivery(v1)
    saved=db.execute("SELECT * FROM factory_delivery_options").fetchall()
    v2store=ProfileStore(db,CullingSettings(),migrate_v7_default=False,enable_shoot_v2=True)
    v2=v2store.snapshot(FACTORY,"less_review")
    assert v2["delivery_selector_version"]==2 and v2["shoot_options"]["enabled"] is False
    assert v2["shoot_options"]["solo_cap"]==1 and v2["shoot_options"]["duo_cap"]==2
    new=deepcopy(v2)
    new["shoot_options"].update(enabled=True,solo_cap=1,duo_cap=1,group_cap=1,static_cap=1)
    new["delivery_options"]["enabled"]=True
    v2store.save_factory_delivery(new,expected=v2)
    assert v2store.snapshot(FACTORY,"less_review")==new
    assert db.execute("SELECT * FROM factory_delivery_options").fetchall()==saved
    assert store.snapshot(FACTORY,"less_review")==v1
    assert v2["shoot_options"]["enabled"] is False
    custom=v2store.save(new,"fixture clone",copy=True)
    assert "delivery_selector_version" not in v2store.snapshot(custom,"less_review")
    for mode in ("automatic","cautious","standard"):
        assert v2store.snapshot(FACTORY,mode)==before[mode]
    for field,val in (("solo_cap",0),("duo_cap",11),("group_cap",True),("context_gap_s",4),
                      ("context_max_span_s",601)):
        with pytest.raises(ValueError):
            validate_shoot_options(dict(SHOOT_DEFAULTS,**{field:val}))
    with pytest.raises(ValueError):
        validate_shoot_options(dict(SHOOT_DEFAULTS,context_gap_s=90,context_max_span_s=30))
    for field,value in (("delivery_selector_version",True),("mode","automatic"),("mode","cautious"),
                        ("mode","standard"),("id","custom"),("variant_policy_version",1)):
        bad=deepcopy(new); bad[field]=value
        with pytest.raises(ValueError):
            validate_decision_policy(bad)
    bad=deepcopy(new); bad["delivery_options"]["enabled"]=False
    with pytest.raises(ValueError):
        validate_decision_policy(bad)
    with pytest.raises(ValueError):
        snapshot_settings(CullingSettings(workflow_version=2),new)
    assert {m:factory_snapshot(m) for m in before}==before
    assert opts().decision_policy["params"]["burst_gap_s"]==before["less_review"]["params"]["burst_gap_s"]
    from otis_culling.culling import delivery_context,shoot_selector_v2
    called=[]
    monkeypatch.setattr(shoot_selector_v2,"apply_shoot_selector",lambda *a: called.append(a))
    delivery_context.apply_delivery_contexts([],opts())
    assert len(called)==1
    delivery_context.apply_delivery_contexts([],opts(enabled=False))
    assert len(called)==1 and not delivery_enabled(opts(enabled=False))
    rows=[row(tmp_path,f"{i}.jpg",t) for i,t in enumerate((0,20,40,71))]
    rows[1].quality_evidence["policy_result"].update(action="reject",winning="BLUR")
    episodes=lambda rr: list(build_time_episodes(rr,SHOOT_DEFAULTS,ids(rr)))
    assert list(map(ids,episodes(rows)))==[ids(rows[:3]),ids(rows[3:])]
    rows[1].quality_evidence["source_requires_reanalysis"]=True
    assert all(len(ep)==1 for ep in episodes(rows))
    rows[1].quality_evidence.pop("source_requires_reanalysis")
    rows[1].asset.capture_clock["stream"]="b"*64
    assert all(len(ep)==1 for ep in episodes(rows))
    many=[row(tmp_path,f"many{i}.jpg",i) for i in range(65)]
    assert list(map(len,episodes(many)))==[64,1]
    spans=[row(tmp_path,f"span{i}.jpg",i*30) for i in range(8)]
    assert list(map(len,episodes(spans)))==[7,1]
    tied=[row(tmp_path,f"tie{i}.jpg",0) for i in range(2)]
    assert list(map(len,episodes(tied)))==[1,1]
    tied[1].asset.capture_clock=None
    assert list(map(len,episodes(tied)))==[1,1]


def test_static_roles_and_roster_evidence(tmp_path):
    a,b=row(tmp_path,"a.jpg",faces=2),row(tmp_path,"b.jpg",20,faces=2)
    original=deepcopy(a.face_evidence),deepcopy(a.quality_evidence)
    assert resolve_role_view(a).route=="UNKNOWN"
    static=resolve_role_view(a,{"face-0":proof("PICTURED"),"face-1":proof("STATUE")})
    assert static.route=="STATIC" and static.participants==()
    mixed=resolve_role_view(a,{"face-0":proof(),"face-1":proof("PICTURED","BACKGROUND")})
    assert mixed.route=="LIVE" and mixed.participants==("face-0",) and len(mixed.competitors)==2
    mixed=resolve_role_view(a,{"face-0":proof(),"face-1":proof("PICTURED")})
    assert mixed.route=="MIXED"
    for p in (proof("PICTURED",semantic=False),proof("STATUE",geometry=False),
              proof("OBJECT",conflict=True)):
        assert resolve_role_view(a,{"face-0":p,"face-1":proof()}).route=="UNKNOWN"
    assert (a.face_evidence,a.quality_evidence)==original
    noface=row(tmp_path,"object.jpg",faces=0)
    assert resolve_role_view(noface).route=="UNKNOWN"
    obj=resolve_role_view(noface,{"object":(proof("OBJECT"),[.1,.1,.7,.7])})
    assert obj.route=="STATIC"
    v=np.eye(128,dtype=np.float32)
    vectors={a.asset.asset_id:{"face-0":v[0],"face-1":v[1]},
             b.asset.asset_id:{"face-0":v[0],"face-1":v[1]}}
    assert match_roster(view(a),view(b),vectors).state=="DIRECT"
    b.quality_evidence["variant_observation"]["people"].append({"region":[.6,.2,.1,.4],"face_index":None})
    partial=match_roster(view(a),view(b),vectors)
    assert partial.state=="PARTIAL" and partial.count_status=="UNKNOWN"
    b.quality_evidence["variant_observation"]["people"].pop()
    bad=deepcopy(vectors); bad[b.asset.asset_id].pop("face-1")
    assert match_roster(view(a),view(b),bad).state=="UNKNOWN"
    bad=deepcopy(vectors); bad[b.asset.asset_id]["face-1"]=v[0]
    assert match_roster(view(a),view(b),bad).state!="DIRECT"
    bad=deepcopy(vectors); bad[b.asset.asset_id]["face-1"]=v[2]
    assert match_roster(view(a),view(b),bad).state!="DIRECT"
    c=row(tmp_path,"c.jpg",40,faces=2)
    d=row(tmp_path,"d.jpg",60,faces=2)
    assert len(build_roster_anchors([a,b,c,d],Evidence([a,b,c,d])))==3
    assert ids(build_roster_anchors([a,b,c],Evidence([a,b,c],missing=[ids((a,c))])))==ids((a,b))


def test_background_context_and_content_boundaries(tmp_path):
    from otis_culling.culling.shoot_evidence_v2 import background_geometry
    from PIL import Image
    from io import BytesIO
    # Synthetic deterministic texture, no real source decode or model.
    a,b,c=[row(tmp_path,f"{i}.jpg",i*20,faces=0) for i in range(3)]
    rgb=np.random.default_rng(19).integers(0,256,(320,450,3),dtype=np.uint8)
    stream=BytesIO(); Image.fromarray(rgb).save(stream,format="PNG")
    a.thumbnail_png=b.thumbnail_png=stream.getvalue()
    geom=background_geometry(a,b)
    assert geom.state=="DIRECT"
    assert background_geometry(a,c).state=="UNKNOWN"
    # Geometry support alone cannot justify a drop with uncovered regions.
    from otis_culling.culling.shoot_evidence_v2 import _content_proof
    a.quality_evidence["effective_scene_intent"]="PORTRAIT"
    b.quality_evidence["effective_scene_intent"]="PORTRAIT"
    roster=RosterEvidence("DIRECT","VERIFIED")
    assert _content_proof(a,b,roster,BackgroundEvidence("DIRECT",False),"LIVE")=="UNKNOWN"
    b.quality_evidence["effective_scene_intent"]="REPORTAGE"
    assert _content_proof(a,b,roster,BackgroundEvidence("DIRECT",True),"LIVE")=="PROTECTED_DISTINCT"
    b.quality_evidence["effective_scene_intent"]="PORTRAIT"
    for i,r in enumerate((a,b,c)):
        r.quality_evidence["burst_v3"]={"scene_id":str(i),"set_id":str(i)}
    evidence=Evidence([a,b,c])
    result=list(build_shoot_contexts([a,b,c],evidence,SHOOT_DEFAULTS))
    assert len(result)==1 and result[0].member_ids==ids((a,b,c))
    assert result[0].coverage_units==(ids((a,b,c)),)
    chain=Evidence([a,b,c],missing=[ids((a,c))])
    assert list(map(lambda x:x.member_ids,build_shoot_contexts([a,b,c],chain,SHOOT_DEFAULTS)))==[ids((a,b)),ids((c,))]
    action=Evidence([a,b,c],distinct=[ids((a,b)),ids((a,c))])
    assert len(list(build_shoot_contexts([a,b,c],action,SHOOT_DEFAULTS)))==2
    class Uncertain(Evidence):
        def pair(self,a,b):
            return direct(a,b,content="UNKNOWN")
    assert list(build_shoot_contexts([a,b,c],Uncertain([a,b,c]),SHOOT_DEFAULTS))[0].coverage_units==tuple((k,) for k in ids((a,b,c)))
    with pytest.raises(FingerprintCancelled):
        list(build_shoot_contexts([a,b,c],evidence,SHOOT_DEFAULTS,lambda:True))


def test_editorial_rank_cap_and_safe_replacement(tmp_path,monkeypatch):
    from otis_culling.culling import shoot_selector_v2 as selector
    from otis_culling.culling.delivery_context import reconcile_delivery,stage_delivery_changes
    from otis_culling.culling.shoot_rank_v2 import rank_shoot_members
    rows=[row(tmp_path,f"{i}.jpg",i*10,focus=.30+i*.01) for i in range(7)]
    evidence=Evidence(rows)
    context=list(build_shoot_contexts(rows,evidence,SHOOT_DEFAULTS))[0]
    assert rank_shoot_members(context,rows,opts(),evidence)[0]==ids(rows)[-1]
    by_id={r.asset.asset_id:r for r in rows}
    for cap in (1,2):
        settings=opts(solo_cap=cap)
        plan=select_shoot_context(context,rows,evidence,settings,settings.decision_policy["shoot_options"],{})
        assert len(plan.survivors)==cap and len(plan.drops)==7-cap
        assert all(d.target_id in plan.survivors for d in plan.drops)
    # A quality-rejected row is neither promoted nor a target.
    rows[0].quality_evidence["policy_result"].update(action="reject",winning="BLUR")
    rows[1].decision.override=True
    rows[2].face_evidence["face_observations"][0]["normalized_face_blur"]=None
    plan=select_shoot_context(context,rows,evidence,opts(),SHOOT_DEFAULTS,{})
    assert ids(rows)[0] not in plan.survivors and ids(rows)[0] not in {d.target_id for d in plan.drops}
    assert set(ids(rows)[1:3])<=set(plan.survivors)
    # Manual/unknown overflow is safe. A legacy dependency outside context
    # protects the otherwise redundant representative.
    source=rows[3]; spare=row(tmp_path,"spare.jpg",5)
    source.quality_evidence["burst_v3"]={"set_id":"s","representative_id":source.asset.asset_id}
    spare.quality_evidence["burst_v3"]={"set_id":"s","representative_id":source.asset.asset_id,
                                      "state":"CONFIRMED","single_clean_pick":True}
    protected=select_shoot_context(context,rows,evidence,opts(),SHOOT_DEFAULTS,{"s":[source,spare]})
    assert source.asset.asset_id in protected.survivors
    source.quality_evidence.pop("burst_v3")
    # Actual dispatcher publication, no native model; fixture provider supplies
    # direct proofs and source records carry real tiny fixture fingerprints.
    class Factory(Evidence):
        def __init__(self,episode,settings,identity,validated_ids,cancel):
            super().__init__(episode)
            self.stats={}
            self.cache=type("Cache",(),{"stats":{}})()
    monkeypatch.setattr(selector,"ShootEpisodeEvidence",Factory)
    selector.apply_shoot_selector(rows,opts(),identity=None)
    dropped=[r for r in rows if policy_disposition(r.status,r.decision,r.quality_evidence)[1]==REASON]
    assert dropped and all(disposition(by_id[r.quality_evidence["delivery_v9"]["replacement_asset_id"]])=="keep" for r in dropped)
    d=dropped[0]; peer=by_id[d.quality_evidence["delivery_v9"]["replacement_asset_id"]]
    peer.decision.override=False
    reconcile_delivery(rows)
    assert disposition(d)=="keep" and d.quality_evidence["delivery_v9"]["suspended"]
    peer.decision.override=None
    reconcile_delivery(rows)
    assert disposition(d)=="reject"
    edited=deepcopy(peer)
    edited.quality_evidence["subject_policy"]={"intent":"REPORTAGE"}
    affected=stage_delivery_changes(rows,[edited],invalidate=True)
    assert d.asset.asset_id in {r.asset.asset_id for r in affected}
    assert all("delivery_v9" not in r.quality_evidence for r in affected)
    snapshot=deepcopy([r.quality_evidence for r in rows])
    with pytest.raises(FingerprintCancelled):
        selector.apply_shoot_selector(rows,opts(),should_cancel=lambda:True)
    assert [r.quality_evidence for r in rows]==snapshot
    # Actual legacy fallback branch and direct spare retargeting.
    f,s,p=[row(tmp_path,"fallback-"+name+".jpg",i*10,focus=.3+i*.05)
           for i,name in enumerate(("f","s","p"))]
    fk,sk,pk=ids((f,s,p))
    f.decision.issues.add("EYES_CLOSED")
    f.decision.auto_keep=True
    f.quality_evidence["policy_result"].update(action="reject",winning="EYES_CLOSED",
        raw_winning="EYES_CLOSED",positive_signs=["SHARP_SUBJECT"],
        rules=[dict(code="EYES_CLOSED",action="reject",applies=True,sufficient=True,enabled=True)])
    f.quality_evidence["burst_v3"]=dict(set_id="fallback",representative_id=fk,state="CONFIRMED",
        representative_fallback=dict(version=1,set_id="fallback",representative_id=fk))
    s.decision.auto_keep=False
    s.quality_evidence["burst_v3"]=dict(set_id="fallback",representative_id=fk,
        state="CONFIRMED",single_clean_pick=True)
    assert policy_disposition(f.status,f.decision,f.quality_evidence)==("keep","LESS_REVIEW_BEST_AVAILABLE")
    assert policy_disposition(s.status,s.decision,s.quality_evidence)==("reject","CONFIRMED_DUPLICATE")
    fe=Evidence([f,s,p])
    fc=list(build_shoot_contexts([f,s,p],fe,SHOOT_DEFAULTS))[0]
    fp=select_shoot_context(fc,[f,s,p],fe,opts(),SHOOT_DEFAULTS,{"fallback":[f,s]})
    assert fp.survivors==(pk,) and fp.drops[0].fallback and fp.spare_links==((sk,pk),)
    meta=_metadata(fc,fp,{fk:f,sk:s,pk:p},SHOOT_DEFAULTS)
    for x in (f,s,p): x.quality_evidence["delivery_v9"]=meta[x.asset.asset_id]
    assert disposition(f)=="reject"
    p.decision.override=False
    reconcile_delivery([f,s,p])
    assert disposition(f)=="keep" and s.quality_evidence["delivery_v9"]["suspended"]
    p.decision.override=None
    reconcile_delivery([f,s,p])
    assert disposition(f)=="reject"
    f.quality_evidence["delivery_v9"]["proof"]=None
    assert disposition(f)=="keep"
    # Static focal quality (not pictured eye status).
    x,y=row(tmp_path,"static-x.jpg",faces=1,eyes="CLOSED"),row(tmp_path,"static-y.jpg",20,faces=1)
    x.sharpness,y.sharpness=90,50
    sv={r.asset.asset_id:resolve_role_view(r,{"face-0":proof("PICTURED")}) for r in (x,y)}
    se=Evidence([x,y],views=sv,cap="static_cap",route="STATIC")
    sc=list(build_shoot_contexts([x,y],se,SHOOT_DEFAULTS))[0]
    assert rank_shoot_members(sc,[x,y],opts(),se)==ids((x,y))


def test_pair_cache_trace_and_export_contract(tmp_path,monkeypatch):
    from otis_culling.diagnostics import timing
    from otis_culling.desktop.review_filters import ReviewFilterIndex,eligible_keep_ids,select_export_records,canonical
    from otis_culling.culling import shoot_selector_v2 as selector
    a,b,c=[row(tmp_path,f"{i}.jpg",i*10,focus=.3+i*.01) for i in range(3)]
    calls=[]
    cache=EpisodePairCache()
    def provider(x,y):
        calls.append(ids((x,y)))
        return direct(x,y)
    assert cache.get_or_compute(a,b,"epoch1",provider)==cache.get_or_compute(b,a,"epoch1",provider)
    assert len(calls)==1
    cache.get_or_compute(a,b,"epoch2",provider)
    assert len(calls)==2
    a.source_fingerprints[str(a.asset.path)]["sha256"]="b"*64
    cache.get_or_compute(a,b,"epoch2",provider)
    assert len(calls)==3
    transient=lambda x,y: PairEvidence(reason="ORB_BUDGET",stable=False)
    cache.get_or_compute(a,c,"epoch2",transient)
    cache.get_or_compute(a,c,"epoch2",transient)
    assert not any(key[2]==c.asset.asset_id for key in cache.entries)
    # Actual cached-only adapter must abstain without decode/collect/native work.
    class Cached:
        cached_only=True
        def cached_visual_pair(self,*a): return False
        def collect(self,*a,**k): raise AssertionError("cached-only inference")
    e=ShootEpisodeEvidence([a,b],opts(),Cached(),ids((a,b)))
    assert e.pair(a,b).reason=="CACHED_BACKGROUND_PROOF_UNAVAILABLE"
    assert e.stats["orb_attempts"]==0
    # Use the actual bounded adapter, with synthetic geometry and no native
    # model. Negative background should not spend SFace inference.
    from otis_culling.culling import shoot_evidence_v2 as proof_module
    more=[row(tmp_path,f"budget{i}.jpg",i) for i in range(8)]
    geom_calls=[]
    def unknown_geometry(x,y):
        geom_calls.append(ids((x,y)))
        return BackgroundEvidence(reason="SYNTHETIC_NO_COMMON_BACKGROUND")
    monkeypatch.setattr(proof_module,"background_geometry",unknown_geometry)
    class Fresh(Cached):
        cached_only=False
        def collect(self,*a,**k): raise AssertionError("unverified background spent identity")
    bounded=ShootEpisodeEvidence(more,opts(),Fresh(),ids(more))
    for x in more[1:]:
        bounded.pair(more[0],x)
    assert len(geom_calls)==6 and bounded.stats["orb_attempts"]==6
    assert bounded.pair(more[0],more[-1]).reason=="ORB_BUDGET"
    assert not any(v.reason=="ORB_BUDGET" for v in bounded.cache.entries.values())
    assert canonical(REASON)=="COMPACT_SHOOT"
    # Prepare actual selector metadata and check one logical ID and union mask.
    ev=Evidence([a,b,c])
    ctx=list(build_shoot_contexts([a,b,c],ev,SHOOT_DEFAULTS))[0]
    plan=select_shoot_context(ctx,[a,b,c],ev,opts(solo_cap=2),dict(SHOOT_DEFAULTS,solo_cap=2),{})
    for r in (a,b,c):
        r.quality_evidence["delivery_v9"]=_metadata(ctx,plan,{x.asset.asset_id:x for x in (a,b,c)},SHOOT_DEFAULTS)[r.asset.asset_id]
    keep=[r for r in (a,b,c) if disposition(r)=="keep"]
    assert len(keep)==2
    keep[0].decision.issues.update({"BLUR","MOTION_BLUR"})
    companion=keep[1].asset.path.with_suffix(".raw"); companion.write_bytes(b"raw-fixture")
    keep[1].asset.companions=(companion,)
    index=ReviewFilterIndex()
    for r in (a,b,c): index.update(r)
    expected=eligible_keep_ids(index,{"tag/BLUR","BLUR"})
    result=select_export_records([a,b,c],keep=True,excluded_keys={"tag/BLUR","BLUR"},expected_keep_ids=expected)
    assert ids(result)==ids((keep[1],)) and result[0].asset.companions==(companion,)
    assert len(eligible_keep_ids(index,()))==2
    with pytest.raises(ValueError):
        select_export_records([a,b,c],keep=True,expected_keep_ids={"missing"})
    with pytest.raises(ValueError):
        select_export_records([a,b,c],keep=True,excluded_keys={"tag/BLUR"},expected_keep_ids={"missing"})
    log=tmp_path/"trace.jsonl"
    timing.mark_committed(log,kind="analysis",run_id="run",generation=1,trace_id="trace",records=[a,b,c],settings=opts())
    event=json.loads(log.read_text(encoding="utf-8"))
    assert event["event"]=="RUN_COMMITTED" and event["run_id"]=="run" and event["trace_id"]=="trace"
    assert event["counts"]=={"reject":1,"keep":2}
    timing.mark_committed(tmp_path,kind="analysis",run_id="run",generation=1,trace_id="trace",records=[a],settings=opts())
    app=Path(__file__).resolve().parents[2]/"src/otis_culling/app.py"
    tree=ast.parse(app.read_text(encoding="utf-8"))
    fn=next(n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name=="_analysis_done")
    calls=[n for n in ast.walk(fn) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)]
    assert next(n.lineno for n in calls if n.func.attr=="record_run") < next(n.lineno for n in calls if n.func.attr=="mark_committed")
