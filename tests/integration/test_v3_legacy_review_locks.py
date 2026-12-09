"""Review lock migration attests every physical member before changing an ID."""
from hashlib import sha1, sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.desktop.review_controller import ReviewHistory
from otis_culling.domain.ids import compute_asset_id
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.storage.review_locks import ReviewLocks, remember_review_lock, restore_scan_choice
from otis_culling.storage.transactions import atomic_write


class LegacyReviewTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.jpg, self.raw = self.base / "Album-JPG", self.base / "Album-RAW"
        self.jpg.mkdir()
        self.raw.mkdir()
        self.history = ReviewHistory(self.base / "test.db")
        self.addCleanup(self.history.close)
        self.db = self.history.connection
        self.db.execute("""CREATE TABLE session_catalog(run_id TEXT PRIMARY KEY,source_root TEXT,
                          raw_root TEXT,settings_json TEXT,created_at_utc TEXT)""")
        self.db.execute("""CREATE TABLE run_photo_snapshots(run_id TEXT,asset_id TEXT,payload_json TEXT)""")
        self.counter = 0

    def frame(self, name, *, dual=False, content=b"jpeg", raw_content=b"raw"):
        path = self.jpg / name
        path.write_bytes(content)
        companion = self.raw / (path.stem + ".NEF")
        companions = ()
        if dual:
            companion.write_bytes(raw_content)
            companions = (companion,)
        root_id = sha1(("JPG|" + str(self.jpg).casefold()).encode()).hexdigest()[:20]
        new_id = sha256((root_id + "|" + name + "|JPG").encode()).hexdigest()
        old_id = compute_asset_id(root_id, name, "JPG") if dual else sha1(
            (str(self.jpg).casefold() + "|" + name.casefold()).encode()).hexdigest()
        asset = PhotoAsset(new_id, path, self.jpg, name, companions=companions)
        rec = SimpleNamespace(asset=asset, decision=PhotoDecision(new_id), status="OK",
                              source_fingerprints=capture_source_fingerprints((path,*companions)))
        return old_id, rec

    def snapshot(self, rec, old_id, choice, *, legacy=True):
        self.counter += 1
        run = str(self.counter)
        raw = self.raw if rec.asset.companions else None
        self.db.execute("INSERT INTO session_catalog VALUES(?,?,?,?,?)",
                        (run, str(self.jpg), str(raw) if raw else None,
                         json.dumps({"workflow_version": 2 if legacy else 3}), f"{self.counter:04d}"))
        def member(path):
            return dict(role="JPG" if path.parent == self.jpg else "RAW", relative=path.name,
                        analysis_fingerprint=rec.source_fingerprints.get(str(path)))
        payload = dict(primary=member(rec.asset.path), companions=[member(p) for p in rec.asset.companions],
                       decision={"override": choice}, pair_conflict=rec.asset.pair_conflict)
        self.db.execute("INSERT INTO run_photo_snapshots VALUES(?,?,?)", (run, old_id, json.dumps(payload)))
        return run

    def locks(self, dual=False):
        return ReviewLocks(self.db, (self.jpg, self.raw if dual else None))

    def test_uppercase_both_legacy_formats_and_replaced_companions(self):
        for dual, name, keep in ((False, "DSC_0041.JPG", False), (True, "DSC_0042.JPG", True)):
            old_id, rec = self.frame(name, dual=dual)
            self.assertNotEqual(old_id, rec.asset.asset_id)
            run = self.snapshot(rec, old_id, keep)
            self.history.record_many([(old_id, None, keep)], run_id=run)
            self.assertIs(self.locks(dual).choice(rec), keep)
            if dual:
                _, changed = self.frame(name, dual=True, raw_content=b"different raw")
            else:
                _, changed = self.frame(name, content=b"different jpg")
            self.assertIsNone(self.locks(dual).choice(changed))
            self.history.undo(run_id=run)
            self.assertIsNone(self.locks(dual).choice(rec))
            self.history.redo(run_id=run)
            self.assertIs(self.locks(dual).choice(rec), keep)
        other = self.base / "Elsewhere"
        other.mkdir()
        old_root, self.jpg = self.jpg, other
        _, other_rec = self.frame("DSC_0041.JPG")
        self.assertIsNone(self.locks().choice(other_rec))
        self.jpg = old_root

    def test_newest_snapshot_case_conflict_and_unattested_history_abstain(self):
        old_id, rec = self.frame("DSC_A.JPG")
        self.snapshot(rec, old_id, True)
        self.assertTrue(self.locks().choice(rec))
        self.snapshot(rec, old_id, None)
        self.assertIsNone(self.locks().choice(rec))
        rec.source_fingerprints = {}
        self.snapshot(rec, old_id, True)
        _, fresh = self.frame("DSC_A.JPG")
        self.assertIsNone(self.locks().choice(fresh))
        old_id, a = self.frame("Case.JPG")
        self.snapshot(a, old_id, False)
        _, b = self.frame("case.jpg")
        self.snapshot(b, old_id, True)
        self.assertIsNone(self.locks().choice(a))
        self.assertIsNone(self.locks().choice(b))
        a.asset.pair_conflict = True
        self.assertIsNone(self.locks().choice(a))

    def test_matching_legacy_and_v3_id_does_not_trust_naked_override(self):
        old_id, rec = self.frame("lower.jpg", dual=True)
        self.assertEqual(old_id, rec.asset.asset_id)
        run = self.snapshot(rec, old_id, True)
        self.history.record_many([(old_id, None, True)], run_id=run)
        self.assertTrue(self.locks(True).choice(rec))
        _, changed = self.frame("lower.jpg", dual=True, content=b"replacement")
        self.assertTrue(self.history.current_override(changed.asset.asset_id))
        self.assertIsNone(self.locks(True).choice(changed))

    def test_real_v3_click_precedes_legacy_undo_and_survives_restart(self):
        old_id, rec = self.frame("UPPER.JPG")
        run = self.snapshot(rec, old_id, False)
        self.history.record_many([(old_id, None, False)], run_id=run)
        window = SimpleNamespace(settings=CullingSettings(workflow_version=3), source_folder=self.jpg,
                                 raw_folder=None, _live_generation=1, session_catalog=SimpleNamespace(connection=self.db))
        self.assertIs(restore_scan_choice(window, rec), False)
        new = rec.asset.asset_id
        with atomic_write(self.db):
            self.history.record_many([(new, rec.decision.override, True)], run_id="new")
            rec.decision.set_manual(True)
            remember_review_lock(self.db, rec, (self.jpg, None))
        self.assertIs(restore_scan_choice(window, rec, final=True), True)
        _, rec.decision.override = self.history.undo(run_id="new")
        remember_review_lock(self.db, rec, (self.jpg, None))
        self.assertIs(self.locks().choice(rec), False)
        _, rec.decision.override = self.history.redo(run_id="new")
        remember_review_lock(self.db, rec, (self.jpg, None))
        self.assertIs(self.locks().choice(rec), True)
        self.assertEqual(self.history.current_overrides([new]), {new: True})
        _, changed = self.frame("UPPER.JPG", content=b"replaced")
        self.assertIsNone(self.locks().choice(changed))


if __name__ == "__main__":
    unittest.main()
