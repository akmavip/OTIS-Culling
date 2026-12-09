"""Small deterministic contracts only; no images, model inference or Qt."""
import sqlite3
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from otis_culling.core import CullingSettings, PhotoAsset
from otis_culling.domain.settings import DELIVERY_DEFAULTS, SettingsValidationError, validate_decision_policy
from otis_culling.otis_profiles import ProfileStore, factory_snapshot, delivery_enabled, delivery_options
from otis_culling.sources.capture_timeline import capture_clock, chronological_runs
from otis_culling.storage.identity_cache import IdentityCache, identity_key, normalize_vector
from otis_culling.models.face_identity import SFaceAdapter, valid_box


class G1Contracts(unittest.TestCase):
    def test_settings(self):
        with sqlite3.connect(":memory:", isolation_level=None) as db:
            store = ProfileStore(db, CullingSettings())
            self.assertEqual(store.default(), ("otis", "automatic"))
            fresh=store.snapshot("otis", "less_review")
            self.assertEqual(delivery_options(fresh), DELIVERY_DEFAULTS)
            validate_decision_policy(fresh)
            self.assertTrue(delivery_enabled(CullingSettings(workflow_version=3,decision_policy=fresh)))
            old=deepcopy(fresh)
            old.pop("delivery_context_version"); old.pop("delivery_options")
            self.assertIsNone(delivery_options(old))
            self.assertFalse(delivery_enabled(CullingSettings(workflow_version=3,decision_policy=old)))
            self.assertIsNone(delivery_options(store.snapshot("otis","automatic")))
            bad=deepcopy(fresh); bad["delivery_options"]["duo_cap"]=5
            with self.assertRaises(SettingsValidationError):
                validate_decision_policy(bad)
            fresh["delivery_options"]["solo_cap"]=7
            fresh["delivery_options"]["enabled"]=False
            store.save_factory_delivery(fresh)
            self.assertEqual(store.snapshot("otis","less_review")["delivery_options"],fresh["delivery_options"])
            self.assertFalse(delivery_enabled(CullingSettings(workflow_version=3,decision_policy=fresh)))
            self.assertEqual(factory_snapshot("less_review")["delivery_options"], DELIVERY_DEFAULTS)
            custom=store.save(fresh,"custom",copy=True)
            self.assertIsNone(delivery_options(store.snapshot(custom,"less_review")))

    def test_clock(self):
        data={36867:"2026:01:01 10:00:00",37521:"123",42033:"camera1"}
        local=capture_clock({},data)
        self.assertEqual(local["kind"],"LOCAL")
        utc=capture_clock({},dict(data, **{} ) | {36881:"+07:00"})
        self.assertEqual(utc["kind"],"UTC")
        self.assertAlmostEqual(local["seconds"]-utc["seconds"],25200)
        self.assertIsNone(capture_clock({}, {36867:data[36867]}))
        self.assertIsNone(capture_clock({},data | {36881:"bad"}))
        def row(key, clock):
            a=PhotoAsset(key,Path("fixture")/(key+".jpg"),Path("fixture"),key,capture_clock=clock)
            return SimpleNamespace(asset=a)
        first=row("a",local | {"sequence":1})
        second=row("b",local | {"seconds":local["seconds"]+1,"sequence":2})
        third=row("c",None)
        runs=list(chronological_runs([third,second,first]))
        self.assertEqual([[r.asset.asset_id for _,r in run] for run in runs],[["a","b"],["c"]])
        self.assertEqual(len(list(chronological_runs([first,row("d",local)]))),2)

    def test_identity_cache(self):
        self.assertIsNone(normalize_vector([0]*128))
        self.assertIsNone(normalize_vector([1]*127))
        self.assertIsNone(normalize_vector([float("nan")]*128))
        box=[.1,.2,.3,.4]
        self.assertTrue(valid_box(box))
        self.assertFalse(valid_box([0,0,2,2]))
        key=identity_key("a"*64,"scope","face-0",box)
        self.assertNotEqual(key,identity_key("a"*64,"scope","face-1",box))
        self.assertNotEqual(key,identity_key("a"*64,"scope","face-0",box,preprocess="other"))
        with sqlite3.connect(":memory:",isolation_level=None) as db:
            cache=IdentityCache(db)
            cache.put_many({key:np.ones(128)})
            self.assertAlmostEqual(float(np.linalg.norm(cache.get(key))),1.,places=6)
            db.execute("UPDATE face_identity_v9_v1 SET vector=?", (b"bad",))
            self.assertIsNone(cache.get(key))
        self.assertIsNotNone(SFaceAdapter(Path("nonexistent-fixture")).failure)


class G2Contracts(unittest.TestCase):
    def test_roster_and_occlusion(self):
        from otis_culling.models.delivery_roster import complete_match, bridged_occlusion, match_faces
        def roster(ids, missing=False):
            boxes = {"A":[.1,.1,.2,.5],"B":[.5,.1,.2,.5],"C":[.7,.1,.2,.5]}
            faces = {k:boxes[k] for k in ids}
            bodies = dict(faces)
            if missing:
                bodies["hidden"]=boxes["B"]
            count=len(ids)+int(missing)
            return dict(kind="DUO" if count==2 else "GROUP", actual_count=count,
                        visible_count=len(ids), faces=faces,bodies=bodies,
                        linked={k:k for k in ids},missing=["hidden"] if missing else [])
        vectors={k:np.eye(128)[i] for i,k in enumerate("ABC")}
        a,b=roster("AB"),roster("AB")
        self.assertEqual(complete_match(a,b,vectors,vectors),{"A":"A","B":"B"})
        self.assertIsNone(complete_match(a,roster("AC"),vectors,vectors))
        self.assertIsNone(complete_match(a,roster("ABC"),vectors,vectors))
        self.assertTrue(bridged_occlusion(a,roster("A",True),b,vectors,vectors,vectors))
        self.assertFalse(bridged_occlusion(a,roster("A",True),roster("AC"),vectors,vectors,vectors))
        ambiguous={"A":vectors["A"],"B":vectors["A"]}
        self.assertEqual(match_faces(a["faces"],b["faces"],ambiguous,ambiguous),{})
        self.assertIsNone(complete_match(a,b,{},vectors))

    def test_role_unknown_does_not_remove_defects(self):
        from otis_culling.models.delivery_roster import annotate_roster
        r=SimpleNamespace(face_evidence={"face_observations":[{"face_id":"A","face_region":[.1,.2,.2,.2]},
                    {"face_id":"B","face_region":[.5,.2,.2,.2]}]},quality_evidence={
                    "subject_context":{"face_ids":["A"],"body_ids":[],"unmeasured_body_ids":[]},
                    "subject_roles_v5":{"A":{"role":"PRIMARY"},"B":{"role":"UNKNOWN"}},
                    "variant_observation":{"people":[]}})
        self.assertEqual(annotate_roster(r)["kind"],"UNKNOWN")
        r.quality_evidence["subject_roles_v5"]["B"]["role"]="BACKGROUND"
        self.assertEqual(annotate_roster(r)["kind"],"SOLO")
        self.assertEqual(annotate_roster(r)["static_role"],"UNKNOWN")
        self.assertEqual(len(r.face_evidence["face_observations"]),2)


class G3Contracts(unittest.TestCase):
    def test_selector_precedence_and_budget(self):
        from otis_culling.core import PhotoDecision, disposition
        from otis_culling.engine import PhotoAnalysis
        from otis_culling.culling.delivery_context import apply_delivery_contexts, KEY
        from base64 import b64encode
        from otis_culling.models.delivery_roster import annotate_roster
        snapshot=factory_snapshot("less_review")
        settings=CullingSettings(workflow_version=3,decision_policy=snapshot)
        profile={**snapshot}
        def row(k,sec,action="keep",manual=None):
            a=PhotoAsset(k,Path("fixture")/(k+".jpg"),Path("fixture"),k,
                capture_clock={"version":1,"stream":"1"*64,"kind":"LOCAL","seconds":sec,"sequence":None})
            d=PhotoDecision(asset_id=k,override=manual)
            r=PhotoAnalysis(asset=a,decision=d,phash=bytes(32),color_signature=(10.,10.,10.),sharpness=100.,
                status="OK",face_evidence={"eye_status":"NO_FACE","face_observations":[]})
            r.source_fingerprints={str(a.path):{"sha256":"a"*64}}
            r.quality_evidence={"variant_observation":{"status":"MEASURED","people":[],"size":[32,32],"frame":b64encode(bytes(4096)).decode()},
                "policy_result":{"profile":profile,"action":action,"winning":"BLUR" if action=="reject" else "NO_ISSUE"}}
            annotate_roster(r)
            return r
        rows=[row("a",100),row("b",101),row("c",102,"reject"),row("d",150),row("e",151,manual=True)]
        apply_delivery_contexts(rows,settings)
        self.assertEqual([disposition(r) for r in rows],["keep","reject","reject","reject","keep"])
        self.assertEqual(rows[1].quality_evidence[KEY]["replacement_asset_id"],"a")
        self.assertEqual(rows[2].quality_evidence["policy_result"]["final_reason"],"BLUR")
        self.assertEqual(rows[3].quality_evidence[KEY]["replacement_asset_id"],"e")
        self.assertEqual(rows[0].quality_evidence["delivery_summary_v9"]["denominator"],5)
        self.assertEqual(rows[0].quality_evidence["delivery_summary_v9"]["final_keep"],2)
        # No changes to the input photo family, and no cap when disabled.
        off=deepcopy(snapshot)
        off["delivery_options"]["enabled"]=False
        apply_delivery_contexts(rows,CullingSettings(workflow_version=3,decision_policy=off))
        self.assertEqual([disposition(r) for r in rows],["keep","keep","reject","keep","keep"])

    def test_person_context_and_safe_budget(self):
        from otis_culling.core import PhotoDecision, disposition
        from otis_culling.engine import PhotoAnalysis
        from otis_culling.culling.delivery_context import apply_delivery_contexts, KEY
        from base64 import b64encode
        from otis_culling.models.delivery_roster import annotate_roster
        snapshot=factory_snapshot("less_review")
        snapshot["delivery_options"].update(target_min_percent=25,target_max_percent=30)
        settings=CullingSettings(workflow_version=3,decision_policy=snapshot)
        def row(k,sec,who,pose=0,manual=None):
            a=PhotoAsset(k,Path("fixture")/(k+".jpg"),Path("fixture"),k,
                capture_clock={"version":1,"stream":"2"*64,"kind":"LOCAL","seconds":sec,"sequence":None})
            d=PhotoDecision(asset_id=k,override=manual)
            face={"face_id":"face-0","face_region":[.4,.2,.2,.2],"validity":"VALID",
                  "significance":"SUBJECT","normalized_face_blur":.9,"face_width_px":100}
            r=PhotoAnalysis(asset=a,decision=d,phash=bytes(32),color_signature=(10.,10.,10.),sharpness=100.,
                status="OK",face_evidence={"face_observations":[face]})
            r.source_fingerprints={str(a.path):{"sha256":"a"*64}}
            r.quality_evidence={"variant_observation":{"status":"MEASURED","people":[{"face_index":0,"region":[.3,.1,.4,.8],
                "pose":{str(j):[pose if j in (13,14) else 0.,0.] for j in (11,12,13,14,15,16)}}],
                "size":[32,32],"frame":b64encode(bytes(4096)).decode()},
                "subject_context":{"face_ids":["face-0"],"body_ids":["body-0"],"unmeasured_body_ids":[]},
                "subject_roles_v5":{"face-0":{"role":"PRIMARY"},"body-0":{"role":"PRIMARY"}},
                "policy_result":{"profile":snapshot,"action":"keep","winning":"NO_ISSUE"}}
            annotate_roster(r)
            r.who=who
            return r
        class Identity:
            cached_only=True
            def collect(self,r):
                return {"face-0":np.eye(128)[r.who]} if r.who is not None else {}
        rows=[row("a",100,0),row("b",101,0,.1),row("c",102,0,.35),
              row("d",103,1),row("e",104,0),row("f",105,None)]
        apply_delivery_contexts(rows,settings,Identity())
        self.assertEqual(disposition(rows[0]),"keep")
        self.assertEqual(disposition(rows[1]),"reject")
        self.assertEqual(disposition(rows[2]),"reject")
        self.assertEqual(rows[2].quality_evidence[KEY]["reason"],"DELIVERY_BUDGET")
        self.assertTrue(all(disposition(r)=="keep" for r in rows[3:]))
        for r in rows:
            if r.quality_evidence.get(KEY,{}).get("reason"):
                target=r.quality_evidence[KEY]["replacement_asset_id"]
                self.assertEqual(disposition(next(p for p in rows if p.asset.asset_id==target)),"keep")

    def test_core_priority(self):
        from otis_culling.core import policy_disposition, PhotoDecision
        p=factory_snapshot("less_review")
        q={"policy_result":{"profile":p,"action":"keep","winning":"NO_ISSUE"},
           "delivery_v9":{"version":1,"context_id":"context","reason":"CONTEXT_CAP","replacement_asset_id":"b"}}
        d=PhotoDecision(asset_id="a")
        self.assertEqual(policy_disposition("OK",d,q),("reject","CONTEXT_CAP"))
        d.override=True
        self.assertEqual(policy_disposition("OK",d,q),("keep","MANUAL"))
        self.assertEqual(policy_disposition("ERROR",d,q),("technical","ERROR"))
        d.override=None
        q["merge_protected"]=True
        self.assertEqual(policy_disposition("OK",d,q),("review","MERGE_SOURCE"))



class G4Contracts(unittest.TestCase):
    def test_factory_edit_and_snapshot(self):
        from otis_culling.otis_profiles import factory_delivery_only
        with sqlite3.connect(":memory:", isolation_level=None) as db:
            store=ProfileStore(db,CullingSettings())
            old=store.snapshot("otis","less_review")
            draft=deepcopy(old)
            draft["delivery_options"]["solo_cap"]=6
            self.assertTrue(factory_delivery_only(old,draft))
            self.assertEqual(store.save_factory_delivery(draft,expected=old),"otis")
            self.assertEqual(store.snapshot("otis","less_review"),draft)
            self.assertEqual(old["delivery_options"]["solo_cap"],5)
            with self.assertRaises(ValueError):
                store.save_factory_delivery(old,expected=old)
            changed=deepcopy(draft)
            changed["params"]["eye_sensitivity"]=0
            self.assertFalse(factory_delivery_only(draft,changed))
            with self.assertRaises(ValueError):
                store.save_factory_delivery(changed)
            self.assertIsNone(delivery_options(store.snapshot("otis","cautious")))

    def test_manual_closure_history_and_outcome(self):
        import tempfile
        from otis_culling.core import PhotoDecision, disposition, record_outcome
        from otis_culling.engine import PhotoAnalysis
        from otis_culling.culling.delivery_context import KEY, stage_delivery_changes
        from otis_culling.culling.scenes import stage_related_choices
        from otis_culling.storage.session_catalog import SessionCatalog
        profile=factory_snapshot("less_review")
        settings=CullingSettings(workflow_version=3,decision_policy=profile,eye_sensitivity=0,blur_sensitivity=0)
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            def row(k, context=None, target=None):
                (root/(k+".jpg")).write_bytes(b"fixture-not-an-image")
                a=PhotoAsset(k,root/(k+".jpg"),root,k+".jpg")
                r=PhotoAnalysis(asset=a,decision=PhotoDecision(asset_id=k),status="OK",workflow_version=3)
                r.quality_evidence={"policy_result":{"profile":deepcopy(profile),"action":"keep","winning":"NO_ISSUE"}}
                if context:
                    r.quality_evidence[KEY]={"version":1,"context_id":context,"legacy_set_id":None,"legacy_rep_id":None}
                if target:
                    r.quality_evidence[KEY].update(reason="CONTEXT_CAP",replacement_asset_id=target,replacement_name=target+".jpg")
                return r
            a,b,c=row("a","ctx","b"),row("b","ctx"),row("c","other")
            a.quality_evidence["delivery_summary_v9"]={"version":1,"denominator":3,"final_keep":2}
            rows=[a,b,c]
            self.assertEqual([record_outcome(r) for r in rows],[False,True,True])
            catalog=SessionCatalog(root/"fixture.db")
            try:
                entry=catalog.record_run(root,None,source_mode=settings.source_mode,records=rows,settings=settings)
                changed=deepcopy(b);changed.decision.override=False
                staged=stage_related_choices(rows,[changed])
                by_id={r.asset.asset_id:r for r in staged}
                self.assertEqual(set(by_id),{"a","b"})
                self.assertTrue(by_id["a"].quality_evidence[KEY]["suspended"])
                self.assertEqual(record_outcome(by_id["a"]),True)
                self.assertEqual(record_outcome(a),False)
                catalog.update_decisions(entry.run_id,staged,manual_review=True,manual_asset_ids={"b"})
                loaded=list(catalog.load_run(entry.run_id))
                restored={r.asset.asset_id:r for r in loaded}
                self.assertTrue(restored["a"].quality_evidence[KEY]["suspended"])
                self.assertEqual([record_outcome(restored[k]) for k in "abc"],[True,False,True])
                undo=deepcopy(restored["b"]);undo.decision.override=None
                staged=stage_related_choices(loaded,[undo])
                by_id={r.asset.asset_id:r for r in staged}
                self.assertEqual(record_outcome(by_id["a"]),False)
                self.assertFalse(by_id["a"].quality_evidence[KEY]["suspended"])
                invalidated=stage_delivery_changes(loaded,[deepcopy(restored["b"])],invalidate=True)
                self.assertTrue(all(KEY not in r.quality_evidence for r in invalidated))
                self.assertIn(KEY,restored["a"].quality_evidence)
            finally:
                catalog.close()

    def test_cache_readonly_and_missing(self):
        import tempfile
        from unittest.mock import patch
        from otis_culling.models.face_identity import IdentityRun
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"fixture.db"
            db=sqlite3.connect(path,isolation_level=None)
            cache=IdentityCache(db)
            a=PhotoAsset("a",Path("fixture/a.jpg"),Path("fixture"),"a.jpg")
            box=[.1,.1,.2,.2]
            from hashlib import sha256
            key=identity_key("a"*64,sha256(str(a.root).encode()).hexdigest(),"face-0",box)
            cache.put_many({key:np.ones(128)})
            db.close()
            db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)
            try:
                record=SimpleNamespace(asset=a,status="OK",quality_evidence={},diagnostics=[],
                    source_fingerprints={str(a.path):{"sha256":"a"*64}},
                    face_evidence={"face_observations":[{"face_id":"face-0","validity":"VALID","face_region":box}]})
                with patch("otis_culling.models.face_identity.SFaceAdapter",side_effect=AssertionError("must not initialize model")):
                    run=IdentityRun(SimpleNamespace(connection=db),cached_only=True)
                    self.assertIn("face-0",run.collect(record))
                    self.assertEqual(IdentityRun(cached_only=True).collect(record),{})
                self.assertEqual(db.execute("SELECT COUNT(*) FROM face_identity_v9_v1").fetchone()[0],1)
            finally:
                db.close()


class G5Contracts(unittest.TestCase):
    def test_independent_caps(self):
        from unittest.mock import patch
        from collections import defaultdict
        from otis_culling.culling.delivery_context import _select_context
        from otis_culling.core import PhotoDecision
        from otis_culling.engine import PhotoAnalysis
        profile=factory_snapshot("less_review")
        settings=CullingSettings(workflow_version=3,decision_policy=profile)
        for kind,count,cap in (("SOLO",1,5),("DUO",2,3),("GROUP",4,1),("SCENE",0,1)):
            with self.subTest(kind=kind):
                rows=[]
                for i in range(6):
                    k=str(i)
                    a=PhotoAsset(k,Path("fixture")/(k+".jpg"),Path("fixture"),k)
                    r=PhotoAnalysis(asset=a,decision=PhotoDecision(asset_id=k),status="OK")
                    r.source_fingerprints={str(a.path):{"sha256":"a"*64}}
                    r.quality_evidence={"policy_result":{"profile":profile,"action":"keep","winning":"NO_ISSUE"},
                        "variant_observation":{"status":"MEASURED"},
                        "delivery_roster_v9":{"kind":kind,"actual_count":count}}
                    rows.append(r)
                # Pure branch contract: six verified independent pose representatives.
                with patch("otis_culling.culling.delivery_context._relation",return_value="MAJOR"), \
                     patch("otis_culling.culling.delivery_context._rank",return_value=[str(i) for i in range(6)]):
                    plan=_select_context(rows,{},settings,profile["delivery_options"],defaultdict(list),None)
                self.assertEqual(len(plan["selected"]),cap)
                self.assertEqual(len(plan["drops"]),6-cap)
                self.assertTrue(all(target in plan["selected"] for _,target in plan["drops"].values()))

    def test_guarded_closed_eye_fallback(self):
        from otis_culling.core import PhotoDecision, policy_disposition
        profile=factory_snapshot("less_review")
        d=PhotoDecision(asset_id="a",auto_keep=True,issues={"EYES_CLOSED"})
        q={"policy_result":{"profile":profile,"action":"reject","winning":"EYES_CLOSED",
                "raw_winning":"EYES_CLOSED","positive_signs":["SHARP_SUBJECT"],
                "rules":[{"applies":True,"code":"EYES_CLOSED","enabled":True,"sufficient":True,"action":"reject"}]},
           "burst_v3":{"set_id":"s","state":"CONFIRMED","representative_id":"a",
                       "representative_fallback":{"version":1,"set_id":"s","representative_id":"a"}},
           "delivery_v9":{"version":1,"context_id":"ctx","reason":"CONTEXT_CAP","replacement_asset_id":"b"}}
        self.assertEqual(policy_disposition("OK",d,q),("keep","LESS_REVIEW_BEST_AVAILABLE"))
        q["policy_result"]["rules"].append({"applies":True,"code":"BLUR","enabled":False,"sufficient":True,"action":"reject"})
        self.assertEqual(policy_disposition("OK",d,q),("reject","EYES_CLOSED"))


if __name__ == "__main__":
    unittest.main()
