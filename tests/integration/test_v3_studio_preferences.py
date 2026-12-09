"""Exercise the real local ledger, grouped gates, corrections and recommendations."""
from hashlib import sha256
import json
import sqlite3
import unittest

from otis_culling.learning.preferences import PreferenceService
from otis_culling.learning.studio import StudioPreferences
from otis_culling.learning.studio_model import Vote, evaluate
from otis_culling.storage.transactions import atomic_write


def photo(key, sharpness=50., *, smile=0., flagged=True, protected=False):
    return {
        "asset_id": key, "status": "OK",
        "primary": {"role": "JPG", "relative": key + ".jpg",
                    "analysis_fingerprint": {"sha256": sha256(key.encode()).hexdigest()}},
        "sharpness": sharpness,
        "decision": {"issues": ["BLUR"] if flagged else [], "auto_keep": not flagged,
                     "override": None, "machine_rank": None, "revision": 0},
        "face_evidence": {"face_observations": [{"validity": "VALID", "significance": "PRIMARY",
                                                 "smile": smile}]},
        "quality_evidence": {"burst_v3": {"scene_id": "scene"}, "merge_protected": protected},
    }


class StudioTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("CREATE TABLE session_catalog(run_id TEXT PRIMARY KEY,project_id TEXT,settings_json TEXT)")
        self.db.execute("""CREATE TABLE run_photo_snapshots(run_id TEXT REFERENCES session_catalog ON DELETE CASCADE,
                         asset_id TEXT,payload_json TEXT,PRIMARY KEY(run_id,asset_id))""")
        self.db.execute("""CREATE TABLE ui_review_history(id INTEGER PRIMARY KEY,run_id TEXT,asset_id TEXT,
                         after_json TEXT,applied INTEGER)""")
        self.prefs = PreferenceService(self.db)
        self.studio = self.prefs.studio

    def run_entry(self, name, *, workflow=3, learn=True):
        settings = {"workflow_version": workflow, "learn_preferences": learn}
        self.db.execute("INSERT INTO session_catalog VALUES(?,?,?)", (name, name, json.dumps(settings)))
        return settings

    def snapshot(self, run, p):
        self.db.execute("INSERT OR REPLACE INTO run_photo_snapshots VALUES(?,?,?)",
                        (run, p["asset_id"], json.dumps(p)))

    def review(self, run, p, choice):
        p["decision"]["revision"] += 1
        p["decision"]["override"] = choice
        with atomic_write(self.db):
            self.snapshot(run, p)
            self.db.execute("INSERT INTO ui_review_history(run_id,asset_id,after_json,applied) VALUES(?,?,?,1)",
                            (run, p["asset_id"], json.dumps(choice)))
            self.prefs._observe_manual_batch(run, [p])

    def test_rescue_validation_predictions_dedup_and_reset(self):
        for shoot in range(3):
            run = str(shoot)
            settings = self.run_entry(run)
            self.studio.name_shoot(run, "shoot " + run)
            for i in range(100):
                kept = i % 2 == 0
                p = photo(f"{run}_{i}", 80 if kept else 5)
                self.review(run, p, kept)
        report = self.studio.evaluate()
        self.assertEqual((report.count, report.positive, report.shoots), (300, 150, 3))
        self.assertTrue(report.active)
        self.assertAlmostEqual(report.gain, .5)
        fresh = [photo("candidate", 78), photo("bad", 5), photo("never-flagged", flagged=False),
                 photo("donor", 78, protected=True)]
        suggestions = self.studio.rescue(fresh, settings, report)
        self.assertEqual([p["asset_id"] for p,_,_ in suggestions], ["candidate"])
        self.assertIn("Độ nét toàn khung", suggestions[0][2])
        self.assertFalse(fresh[0]["decision"]["auto_keep"])
        self.assertIsNone(fresh[0]["decision"]["override"])
        self.review("0", fresh[2], True)
        self.review("0", fresh[3], True)
        self.assertEqual(self.studio.evaluate().count, 300)
        self.run_entry("copy")
        self.studio.name_shoot("copy", "COPY")
        self.review("copy", photo("0_0", 80), True)
        self.assertEqual(self.studio.evaluate().count, 300)
        self.assertEqual(self.studio.evaluate().shoots, 3)
        self.studio.name_shoot("2", "Shoot 1")
        self.assertFalse(self.studio.evaluate().active)
        self.studio.reset()
        self.assertEqual(self.studio.evaluate().count, 0)
        self.assertFalse(self.studio.shoot("0"))
        # An undo that re-exposes a pre-reset audit event cannot reintroduce it.
        self.studio.name_shoot("0", "new")
        self.prefs._observe_manual_batch("0", [dict(photo("0_0", 80), decision={
            "revision": 2, "override": True, "issues": ["BLUR"], "auto_keep": False})])
        self.assertEqual(self.studio.evaluate().count, 0)
        self.assertIsNotNone(self.db.execute("SELECT 1 FROM ui_review_history LIMIT 1").fetchone())

    def test_pairs_are_explicit_same_scene_genre_validated_and_undoable(self):
        for shoot in range(3):
            run = str(shoot)
            settings = self.run_entry(run)
            self.studio.name_shoot(run, run)
            for i in range(100):
                a = photo(f"a{run}_{i}", 100, smile=0)
                b = photo(f"b{run}_{i}", 85, smile=1)
                self.snapshot(run, a)
                self.snapshot(run, b)
                self.studio.choose_pair(run, "scene", b["asset_id"], a["asset_id"], "smile")
        report = self.studio.evaluate("formal")
        self.assertTrue(report.active)
        self.assertEqual(report.count, 300)
        self.assertEqual(report.gain, 1.)
        a = photo("technical-first", 102)
        b = photo("smile-first", 89, smile=1)
        self.assertEqual([p["asset_id"] for p in self.studio.rank_scene([a,b], settings, report)],
                         ["smile-first", "technical-first"])
        self.assertEqual(self.studio.rank_scene([a,b], settings, self.studio.evaluate("reportage")), [a,b])
        a["decision"]["override"] = True
        self.assertEqual(self.studio.rank_scene([a,b], settings, report), [a,b])
        self.studio.choose_pair("0", "scene", "a0_0", "b0_0", "donor")
        self.assertEqual(self.studio.evaluate("formal").count, 299)
        self.assertFalse(self.studio.evaluate("formal").active)
        self.assertTrue(self.studio.undo_pair("0", "scene"))
        self.assertTrue(self.studio.evaluate("formal").active)
        self.studio.set_genre("0", "scene", "reportage")
        self.assertEqual(self.studio.evaluate("reportage").count, 100)
        self.assertFalse(self.studio.evaluate("formal").active)
        with self.assertRaises(ValueError):
            self.studio.choose_pair("0", "other", "a0_0", "b0_0")
        self.assertEqual(self.studio.evaluate().count, 0)
        p = photo("a1_0", 100, protected=True)
        self.snapshot("1", p)
        self.assertEqual(self.studio.evaluate("formal").count, 199)
        with self.assertRaises(ValueError):
            self.studio.choose_pair("1", "scene", "a1_0", "b1_0")

    def test_optout_history_rollback_and_real_undo(self):
        self.run_entry("on")
        self.studio.name_shoot("on", "wedding")
        p = photo("one")
        self.review("on", p, True)
        self.review("on", p, False)
        self.assertEqual(self.studio.evaluate().positive, 0)
        self.db.execute("UPDATE ui_review_history SET applied=0 WHERE id=2")
        p["decision"].update(override=True, revision=3)
        with atomic_write(self.db):
            self.prefs._observe_manual_batch("on", [p])
        self.assertEqual(self.studio.evaluate().positive, 1)
        with self.assertRaises(RuntimeError):
            with atomic_write(self.db):
                self.review("on", p, False)
                raise RuntimeError()
        self.assertEqual(self.studio.evaluate().positive, 1)
        self.run_entry("off", learn=False)
        self.review("off", photo("two"), True)
        with self.assertRaises(ValueError):
            self.studio.name_shoot("off", "off")
        off_settings = {"workflow_version": 3, "learn_preferences": True}
        self.db.execute("UPDATE session_catalog SET settings_json=? WHERE run_id='off'", (json.dumps(off_settings),))
        self.studio.name_shoot("off", "other")
        # Replaying an old opt-out event after enabling learning is insufficient.
        optout_photo = photo("two")
        optout_photo["decision"].update(override=True, revision=2)
        self.prefs._observe_manual_batch("off", [optout_photo])
        self.assertEqual(self.studio.evaluate().count, 1)
        self.run_entry("old", workflow=2)
        self.review("old", photo("old"), True)
        self.assertIsNotNone(self.prefs.get_for_run("old"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM studio_reviews").fetchone()[0], 1)
        self.db.execute("UPDATE ui_review_history SET applied=0 WHERE run_id='on'")
        p["decision"].update(override=None, revision=4)
        self.prefs._observe_manual_batch("on", [p])
        self.assertEqual(self.studio.evaluate().count, 0)

    def test_duplicated_shoot_disjoint_votes_share_a_fold(self):
        for name in ("shoot1", "shoot2", "copied"):
            self.run_entry(name)
            # Include one shared *unreviewed* frame in differently named shoots.
            if name != "shoot2":
                self.snapshot(name, photo("shared-but-never-reviewed"))
            self.studio.name_shoot(name, name)
            self.review(name, photo(name + "_unique"), True)
        report = self.studio.evaluate()
        self.assertEqual((report.count, report.shoots), (3, 2))

    def test_pitch_corrections_are_versioned_held_out_and_frozen_per_new_run(self):
        from otis_culling.core import CullingSettings
        from otis_culling.learning.pitch import calibrate

        def face(deg):
            return {"face_id": "person", "pitch": deg, "left_ear": .18, "right_ear": .17,
                    "validity": "VALID", "face_width_px": 110, "normalized_face_blur": .3,
                    "visibility": {"left_eye": "CLEAR", "right_eye": "CLEAR"}, "eye_crop_jpeg": "crop"}
        for group in range(3):
            run = str(group)
            self.run_entry(run)
            self.studio.name_shoot(run, "studio " + run)
            for index, deg in enumerate((5, 8, 10, 11, 12, 13, 15, 17, 20, 22)):
                rec = photo(f"eye-{run}-{index}")
                rec["face_evidence"]["face_observations"] = [face(deg)]
                self.snapshot(run, rec)
                self.studio.correct_eye(run, rec["asset_id"], "person", deg >= 12,
                                        photo_revision=0, expected_event=0)
                if group == 2 and index == 8:
                    self.assertIsNone(self.studio.pitch_report().threshold)
        fit = self.studio.pitch_report()
        self.assertEqual((fit.count, fit.shoots, fit.threshold), (30, 3, 12.))
        self.assertLess(fit.heldout_errors, fit.baseline_errors)
        settings = CullingSettings(workflow_version=3)
        frozen = self.studio.for_new_analysis(settings)
        self.assertEqual(frozen.studio_pitch_deg, 12.)
        self.assertEqual(frozen.minimum_eye_openness, settings.minimum_eye_openness)
        self.assertIsNone(self.studio.for_new_analysis(CullingSettings()).studio_pitch_deg)
        with self.assertRaises(ValueError):
            self.studio.correct_eye("0", "eye-0-0", "person", False, photo_revision=0, expected_event=0)
        event, _ = self.studio.last_eye("0", "eye-0-0", "person")
        with self.assertRaises(ValueError):
            self.studio.correct_eye("0", "eye-0-0", "person", False, photo_revision=1, expected_event=event)
        self.studio.correct_eye("0", "eye-0-0", "person", None, photo_revision=0, expected_event=event)
        self.assertIsNone(self.studio.pitch_report().threshold)
        self.assertIsNone(self.studio.for_new_analysis(settings).studio_pitch_deg)
        self.assertEqual(frozen.studio_pitch_deg, 12.)
        rec = photo("unreadable-eyes")
        rec["face_evidence"]["face_observations"] = [dict(face(16), visibility={})]
        self.snapshot("0", rec)
        with self.assertRaises(ValueError):
            self.studio.correct_eye("0", rec["asset_id"], "person", True, photo_revision=0, expected_event=0)
        self.assertEqual(self.studio.evaluate().count, 0)
        self.studio.reset()
        self.assertEqual(self.studio.pitch_report().count, 0)
        independent = [(str(i), "face", str(i%3), i%25, i%25 >= 15) for i in range(60)]
        self.assertIsNone(calibrate(independent, []).threshold)
        # Distinct folders that share any original file are one shoot.
        self.assertEqual(calibrate(independent, [("copied", k) for k in "012"]).shoots, 1)

    def test_thresholds_and_hysteresis(self):
        def votes(errors, keep=50):
            result = []
            for s in "abc":
                for i in range(100):
                    yes = i < keep
                    result.append(Vote((s + str(i),), s, (float(yes),), yes, yes if i >= errors else not yes))
            return result
        self.assertFalse(evaluate(votes(2)).active)
        self.assertTrue(evaluate(votes(3)).active)
        self.assertTrue(evaluate(votes(1), previously_active=True).active)
        self.assertFalse(evaluate(votes(0), previously_active=True).active)
        self.assertFalse(evaluate(votes(20, keep=10)).active)
        self.assertFalse(evaluate(votes(10)[:-1]).active)


if __name__ == "__main__":
    unittest.main()
