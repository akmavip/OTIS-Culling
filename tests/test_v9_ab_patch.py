import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from otis_culling.core import PhotoAsset
from otis_culling.sources.capture_timeline import capture_clock, chronological_runs
from otis_culling.culling.delivery_context import _contexts


class ABContracts(unittest.TestCase):
    def test_clock_fallback(self):
        tags={271:"SONY",272:"ILCE-7M5",36867:"2026:11:01 10:31:48",37521:"521",36881:"+08:00"}
        c=capture_clock({},tags)
        self.assertEqual(c["confidence"],"MODEL_FOLDER")
        self.assertEqual(c["kind"],"UTC")
        self.assertIsNone(capture_clock({}, {k:v for k,v in tags.items() if k!=36881}))
        self.assertIsNone(capture_clock({}, {k:v for k,v in tags.items() if k!=37521}))
        self.assertIsNone(capture_clock({},tags | {36881:"bad"}))
        def row(k,clock,folder="one"):
            root=Path(folder)
            return SimpleNamespace(asset=PhotoAsset(k,root/(k+".jpg"),root,k+".jpg",capture_clock=clock))
        self.assertEqual(len(list(chronological_runs([row("a",c),row("b",c | {"seconds":c["seconds"]+1})]))),1)
        self.assertEqual(len(list(chronological_runs([row("a",c),row("b",c,"two")]))),2)
        self.assertEqual(len(list(chronological_runs([row("a",c),row("b",c)]))),2)
        self.assertNotEqual(c["stream"],capture_clock({},tags | {42033:"serial"})["stream"])

    def test_no_identity_for_singleton_or_gap(self):
        def row(k,sec):
            clock=None if sec is None else {"version":1,"stream":"a"*64,"kind":"UTC","seconds":sec,"sequence":None}
            return SimpleNamespace(asset=PhotoAsset(k,Path("fixture")/(k+".jpg"),Path("fixture"),k,capture_clock=clock))
        class Identity:
            cached_only=True
            def collect(self,rec):
                raise AssertionError("no candidate, no identity inference")
        with patch("otis_culling.culling.delivery_context._valid",return_value=True):
            self.assertEqual(len(list(_contexts([row("a",None),row("b",100),row("c",200)],{"context_gap_s":30,"context_max_span_s":180},Identity(),None))),3)

    def test_diagnostics_reasons_and_fresh_path(self):
        from otis_culling.diagnostics.delivery_patch import keep_explanation, fresh_cache_path
        entries=[dict(code="EYE_UNCERTAIN",action="keep",enabled=True,sufficient=False,applies=True),
                 dict(code="AWAY_FROM_CAMERA",action="keep",enabled=True,sufficient=True,applies=False)]
        explanation=keep_explanation({"rules":entries})
        self.assertIn("m\u1eaft",explanation.lower())
        self.assertIn("b\u1ed1i c\u1ea3nh",explanation.lower())
        self.assertEqual(fresh_cache_path(Path("root"),"a"*32).name,"analysis-fresh-"+"a"*32+".db")
        with self.assertRaises(ValueError):
            fresh_cache_path(Path("root"),"../other")

    def test_linked_focus_coverage(self):
        from otis_culling.media.subject_quality import linked_focus_state
        selected={"face-0":{"focus":{"state":"VALID"}},"body-0":{"focus":{"state":"UNKNOWN"}}}
        self.assertEqual(linked_focus_state(selected,[{"face_index":0}], [{"face_id":"face-0"}]),"VALID")
        self.assertEqual(linked_focus_state(selected,[{"face_index":None}], [{"face_id":"face-0"}]),"UNKNOWN")
        self.assertEqual(selected["body-0"]["focus"]["state"],"UNKNOWN")

    def test_roster_supported_role_not_unknown(self):
        from otis_culling.models.delivery_roster import annotate_roster
        r=SimpleNamespace(face_evidence={"face_observations":[{"face_id":"a","face_region":[.1,.1,.2,.2],"validity":"VALID"},
            {"face_id":"b","face_region":[.5,.1,.2,.2],"validity":"VALID"}]},quality_evidence={
            "subject_context":{"face_ids":["a"],"body_ids":[],"unmeasured_body_ids":[]},
            "subject_roles_v5":{"a":{"role":"PRIMARY"},"b":{"role":"PRIMARY","confidence":"HIGH","supporting_signals":["STANDING_ROW"]}},
            "variant_observation":{"people":[]}})
        self.assertEqual(annotate_roster(r)["kind"],"DUO")
        self.assertEqual(r.quality_evidence["subject_context"]["face_ids"],["a"])
        r.quality_evidence["subject_roles_v5"]["b"]["confidence"]="LOW"
        self.assertEqual(annotate_roster(r)["kind"],"UNKNOWN")

    def test_distinct_sface_fallback_key(self):
        from otis_culling.storage.identity_cache import identity_key, PREPROCESS, FALLBACK_PREPROCESS
        self.assertNotEqual(PREPROCESS,FALLBACK_PREPROCESS)
        box=[.1,.2,.3,.4]
        self.assertNotEqual(identity_key("a"*64,"scope","face",box),
                            identity_key("a"*64,"scope","face",box,preprocess=FALLBACK_PREPROCESS))

    def test_fresh_run_never_restores_old_review(self):
        from otis_culling.storage.review_locks import restore_scan_choice
        from otis_culling.diagnostics.delivery_patch import fresh_run_active, saved_fresh_token
        token="b"*32
        w=SimpleNamespace(_analysis_worker=SimpleNamespace(fresh_cache_token=token,run_generation=7),
            _live_generation=7,_live_run_id="live",_active_catalog_run_id=None,analysis_finished=False,
            settings=SimpleNamespace(workflow_version=3))
        record=SimpleNamespace(decision=SimpleNamespace(override=True,restored_override=True),
            quality_evidence={"fresh_cache_token_v9":token})
        self.assertTrue(fresh_run_active(w))
        self.assertIsNone(restore_scan_choice(w,record,final=True))
        self.assertIsNone(record.decision.override)
        self.assertFalse(record.decision.restored_override)
        self.assertEqual(saved_fresh_token([record]),token)
        self.assertIsNone(saved_fresh_token([SimpleNamespace(quality_evidence={})]))
        with self.assertRaises(ValueError):
            saved_fresh_token([record,SimpleNamespace(quality_evidence={"fresh_cache_token_v9":"../x"})])
        w._live_generation=8
        self.assertFalse(fresh_run_active(w))

    def test_timing_scope_and_call(self):
        from otis_culling.diagnostics import timing
        import json
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"trace.jsonl"
            with timing.run_log(path):
                self.assertEqual(timing.current_log_path(),path)
                self.assertEqual(timing.measure_call("MODEL_TEST",lambda x:x+1,2),3)
            self.assertIsNone(timing.current_log_path())
            row=json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(row["event"],"MODEL_TEST")
            self.assertGreaterEqual(row["elapsed_ms"],0)

    def test_sface_fallback_cache_only_and_no_legacy_overwrite(self):
        import numpy as np
        from hashlib import sha256
        from otis_culling.models.face_identity import IdentityRun
        from otis_culling.storage.identity_cache import IdentityCache,identity_key,FALLBACK_PREPROCESS
        with sqlite3.connect(":memory:",isolation_level=None) as db:
            cache=IdentityCache(db)
            a=PhotoAsset("a",Path("fixture/a.jpg"),Path("fixture"),"a.jpg")
            box=[.1,.1,.2,.2];scope=sha256(str(a.root).encode()).hexdigest()
            k=identity_key("a"*64,scope,"face-0",box,preprocess=FALLBACK_PREPROCESS)
            cache.put_many({k:np.ones(128)})
            record=SimpleNamespace(asset=a,status="OK",quality_evidence={},diagnostics=[],
                 source_fingerprints={str(a.path):{"sha256":"a"*64}},
                 face_evidence={"face_observations":[{"face_id":"face-0","validity":"VALID","face_region":box}]})
            with patch("otis_culling.models.face_identity.SFaceAdapter",side_effect=AssertionError("no inference")):
                result=IdentityRun(SimpleNamespace(connection=db),cached_only=True).collect(record)
                self.assertIn("face-0",result)
            self.assertIsNone(cache.get(identity_key("a"*64,scope,"face-0",box)))
            self.assertEqual(db.execute("select count(*) from face_identity_v9_v1").fetchone()[0],1)

    def test_recovered_clock_survives_saved_refilter(self):
        from dataclasses import replace
        from otis_culling.core import CullingSettings,PhotoDecision
        from otis_culling.engine import PhotoAnalysis
        from otis_culling.otis_profiles import factory_snapshot
        from otis_culling.storage.session_catalog import SessionCatalog
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/"a.jpg").write_bytes(b"fixture")
            a=PhotoAsset("a",root/"a.jpg",root,"a.jpg")
            settings=CullingSettings(workflow_version=3,decision_policy=factory_snapshot("less_review"))
            r=PhotoAnalysis(asset=a,decision=PhotoDecision(asset_id="a"),status="OK",workflow_version=3)
            catalog=SessionCatalog(root/"fixture.db")
            try:
                entry=catalog.record_run(root,None,source_mode=settings.source_mode,records=[r],settings=settings)
                clock=capture_clock({}, {271:"SONY",272:"ILCE-7M5",36867:"2026:11:01 10:31:48",37521:"521",36881:"+08:00"})
                r.asset=replace(r.asset,capture_clock=clock)
                # Unattested values must not be persisted.
                catalog.update_decisions(entry.run_id,[r],persist_analysis=True)
                self.assertIsNone(list(catalog.load_run(entry.run_id))[0].asset.capture_clock)
                r.quality_evidence["capture_clock_recovered_v9"]=True
                catalog.update_decisions(entry.run_id,[r],persist_analysis=True)
                self.assertEqual(list(catalog.load_run(entry.run_id))[0].asset.capture_clock,clock)
            finally:
                catalog.close()

    def test_worker_entry_without_gpu_setting(self):
        # Exercise actual worker entry in isolation, without importing Qt.
        import ast
        from contextlib import nullcontext
        from otis_culling.core import CullingSettings
        from otis_culling.otis_profiles import factory_snapshot
        tree=ast.parse(Path("src/otis_culling/app.py").read_bytes())
        cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="AnalysisWorker")
        run=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=="run")
        ns={"__package__":"otis_culling","__name__":"otis_culling.app"}
        exec(compile(ast.Module(body=[run],type_ignores=[]),"worker_entry_fixture","exec"),ns)
        with tempfile.TemporaryDirectory() as folder:
            called=[]
            worker=SimpleNamespace(checkpoint_path=Path(folder)/"fresh.db",
                settings=CullingSettings(workflow_version=3,decision_policy=factory_snapshot("less_review")),
                progress_clock=SimpleNamespace(participant=nullcontext),force_cold=True,resume_cached=False,
                cpu_fallback=False,fresh_cache_token="a"*32,_completed_results=None,_failure_message=None)
            def analyze():
                called.append(True)
                worker._completed_results=[]
            worker._run_analysis=analyze
            ns["run"](worker)
            self.assertEqual(called,[True])
            self.assertIsNone(worker._failure_message)
            logs=list((Path(folder)/"diagnostics").glob("*.jsonl"))
            self.assertEqual(len(logs),1)
            import json
            events=[json.loads(line)["event"] for line in logs[0].read_text(encoding="utf-8").splitlines()]
            self.assertEqual(events,["ANALYSIS_START","ANALYSIS_END"])
            def fail():
                raise RuntimeError("fixture failure")
            worker._run_analysis=fail
            worker._completed_results=None
            ns["run"](worker)
            self.assertIn("RuntimeError",worker._failure_message)
