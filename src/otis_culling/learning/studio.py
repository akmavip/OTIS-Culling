"""Consent-bound local studio ledger and advisory predictions for v3 snapshots."""
from __future__ import annotations

import json
import re
from statistics import mean

from ..storage.transactions import atomic_write
from .studio_model import (
    VERSION, RESCUE_FEATURES, Vote, difference, evaluate, features, number,
)

GENRES = {"formal": "Ảnh nhóm nghi thức", "portrait": "Chân dung tạo dáng", "reportage": "Phóng sự"}
REASONS = {"preference": "Ưa ảnh này", "hands": "Dáng tay", "smile": "Khoảnh khắc cười",
           "expression": "Biểu cảm", "donor": "Nguồn lấy mặt"}
FLAGS = {"BLUR", "BLUR_SUSPECTED_GLOBAL", "EYES_CLOSED", "HEAD_DOWN_EYE",
         "EYE_UNCERTAIN", "DUPLICATE", "DARK_IMAGE", "TILT_WARNING", "AWAY_FROM_CAMERA",
         "FACE_REGION_UNCERTAIN", "FACE_NOT_VISIBLE", "POSSIBLE_OUTSIDER"}


def scene_id(photo):
    return (photo.get("quality_evidence", {}).get("burst_v3") or {}).get("scene_id")


def digest(photo):
    value = (photo.get("primary", {}).get("analysis_fingerprint") or {}).get("sha256", "")
    return value.lower() if isinstance(value, str) and re.fullmatch("[a-fA-F0-9]{64}", value) else None


def eligible(photo):
    return (photo["status"] == "OK" and bool(digest(photo)) and
            "METRICS_CACHE_STALE_REANALYZE" not in photo.get("diagnostics", ()) and
            not photo.get("quality_evidence", {}).get("merge_protected"))


def flagged(photo):
    return eligible(photo) and bool(FLAGS.intersection(photo["decision"]["issues"]))


def machine_order(photo):
    # Scene order before personalization. Tie-breaking is identical in training
    # and the displayed suggestions, including scenes with no machine ranks.
    rank = number(photo["decision"].get("machine_rank"))
    sharp = number(photo.get("sharpness"))
    return (not photo["decision"]["auto_keep"], rank if rank is not None else float("inf"),
            -(sharp if sharp is not None else -1.), photo["asset_id"])


class StudioPreferences:
    def __init__(self, db):
        self.db = db
        with atomic_write(db):
            db.execute("""CREATE TABLE IF NOT EXISTS studio_shoots (
                       project_id TEXT PRIMARY KEY, shoot TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS studio_members (
                       run_id TEXT NOT NULL REFERENCES session_catalog ON DELETE CASCADE,
                       digest TEXT NOT NULL, PRIMARY KEY(run_id,digest))""")
            # Learn membership from enrolled v3 shoots, including unreviewed
            # frames. Two copied bursts reviewed on disjoint subsets must still
            # travel together through validation.
            db.execute("""CREATE TRIGGER IF NOT EXISTS studio_enrolled_member
                       AFTER INSERT ON run_photo_snapshots WHEN EXISTS(
                          SELECT 1 FROM session_catalog JOIN studio_shoots USING(project_id)
                          WHERE run_id=NEW.run_id AND json_extract(settings_json,'$.workflow_version')=3
                          AND json_extract(settings_json,'$.learn_preferences')=1)
                       BEGIN
                         INSERT OR IGNORE INTO studio_members
                            SELECT NEW.run_id,lower(json_extract(NEW.payload_json,'$.primary.analysis_fingerprint.sha256'))
                            WHERE length(json_extract(NEW.payload_json,'$.primary.analysis_fingerprint.sha256'))=64;
                       END""")
            db.execute("""CREATE TABLE IF NOT EXISTS studio_genres (
                       run_id TEXT NOT NULL REFERENCES session_catalog ON DELETE CASCADE,
                       scene TEXT NOT NULL, genre TEXT NOT NULL, PRIMARY KEY(run_id,scene))""")
            db.execute("""CREATE TABLE IF NOT EXISTS studio_reviews (
                       seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES session_catalog ON DELETE CASCADE,
                       asset_id TEXT NOT NULL, digest TEXT NOT NULL, choice INTEGER NOT NULL,
                       baseline INTEGER NOT NULL, features TEXT NOT NULL, version INTEGER NOT NULL,
                       UNIQUE(run_id, asset_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS studio_pairs (
                       seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES session_catalog ON DELETE CASCADE,
                       scene TEXT NOT NULL, left_id TEXT NOT NULL, right_id TEXT NOT NULL,
                       left_key TEXT NOT NULL, right_key TEXT NOT NULL,
                       choice INTEGER NOT NULL, baseline INTEGER NOT NULL, reason TEXT NOT NULL,
                       features TEXT NOT NULL, version INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS studio_eye_corrections (
                       seq INTEGER PRIMARY KEY AUTOINCREMENT,
                       run_id TEXT NOT NULL REFERENCES session_catalog ON DELETE CASCADE,
                       asset_id TEXT NOT NULL, digest TEXT NOT NULL, face_id TEXT NOT NULL,
                       photo_revision INTEGER NOT NULL, pitch REAL NOT NULL, down INTEGER NOT NULL)""")
            db.execute("""CREATE INDEX IF NOT EXISTS studio_eye_face
                       ON studio_eye_corrections(run_id,asset_id,face_id,seq)""")
            db.execute("""CREATE TABLE IF NOT EXISTS studio_ignored_events (
                       event_id INTEGER PRIMARY KEY,
                       run_id TEXT NOT NULL REFERENCES session_catalog ON DELETE CASCADE)""")
            db.execute("""CREATE TABLE IF NOT EXISTS studio_reset_cursor (
                       singleton INTEGER PRIMARY KEY CHECK(singleton=1), last_id INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS studio_gates (
                       kind TEXT PRIMARY KEY, active INTEGER NOT NULL)""")

    def settings(self, run_id):
        row = self.db.execute("SELECT settings_json FROM session_catalog WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError("Không tìm thấy phiên đã lưu.")
        return json.loads(row[0] or "{}")

    @staticmethod
    def enabled(settings):
        return settings.get("workflow_version", 2) >= 3 and settings.get("learn_preferences") is True

    def _require_learning(self, run_id):
        settings = self.settings(run_id)
        if not self.enabled(settings):
            raise ValueError("Bật học gu trong cài đặt của phiên v3 để ghi lựa chọn.")
        return settings

    def shoot(self, run_id):
        row = self.db.execute("""SELECT shoot FROM session_catalog JOIN studio_shoots USING(project_id)
                                 WHERE run_id=?""", (run_id,)).fetchone()
        return row[0] if row else ""

    def name_shoot(self, run_id, value):
        name = " ".join(value.split()).casefold()
        if not name or len(name) > 120:
            raise ValueError("Nhập tên buổi chụp từ 1 đến 120 ký tự.")
        with atomic_write(self.db):
            self._require_learning(run_id)
            self.db.execute("""INSERT OR REPLACE INTO studio_shoots
                               SELECT project_id,? FROM session_catalog WHERE run_id=?""", (name, run_id))
            self.db.execute("""INSERT OR IGNORE INTO studio_members
                     SELECT a.run_id,lower(json_extract(a.payload_json,'$.primary.analysis_fingerprint.sha256'))
                     FROM run_photo_snapshots a JOIN session_catalog r USING(run_id)
                     WHERE r.project_id=(SELECT project_id FROM session_catalog WHERE run_id=?)
                     AND json_extract(r.settings_json,'$.workflow_version')=3
                     AND json_extract(r.settings_json,'$.learn_preferences')=1
                     AND length(json_extract(a.payload_json,'$.primary.analysis_fingerprint.sha256'))=64""", (run_id,))

    def photos(self, run_id):
        return [json.loads(row[0]) for row in self.db.execute(
            "SELECT payload_json FROM run_photo_snapshots WHERE run_id=? ORDER BY asset_id", (run_id,))]

    def genre(self, run_id, scene):
        row = self.db.execute("SELECT genre FROM studio_genres WHERE run_id=? AND scene=?", (run_id, scene)).fetchone()
        return row[0] if row else "formal"

    def set_genre(self, run_id, scene, genre):
        if genre not in GENRES:
            raise ValueError("Thể loại ảnh chưa được hỗ trợ.")
        with atomic_write(self.db):
            self._require_learning(run_id)
            if not scene or not self.db.execute("""SELECT 1 FROM run_photo_snapshots
                    WHERE run_id=? AND json_extract(payload_json,'$.quality_evidence.burst_v3.scene_id')=? LIMIT 1""",
                                                 (run_id, scene)).fetchone():
                raise ValueError("Không tìm thấy cảnh trong phiên.")
            self.db.execute("INSERT OR REPLACE INTO studio_genres VALUES (?,?,?)", (run_id, scene, genre))

    def withdraw(self, run_id, asset_id):
        self.db.execute("DELETE FROM studio_reviews WHERE run_id=? AND asset_id=?", (run_id, asset_id))

    def ignore_review(self, run_id, asset_id):
        self.withdraw(run_id, asset_id)
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='ui_review_history'").fetchone():
            # An opaque audit cursor prevents a later undo/redo from admitting
            # an opted-out choice. No decision or measurement is retained here.
            self.db.execute("""INSERT OR IGNORE INTO studio_ignored_events
                        SELECT id,run_id FROM ui_review_history WHERE run_id=? AND asset_id=?
                        AND applied=1 ORDER BY id DESC LIMIT 1""", (run_id, asset_id))

    def observe(self, run_id, photo, choice, settings, event_id):
        # Called inside the same write as the authoritative audited review.
        self.withdraw(run_id, photo["asset_id"])
        reset = self.db.execute("SELECT last_id FROM studio_reset_cursor WHERE singleton=1").fetchone()
        ignored = self.db.execute("SELECT 1 FROM studio_ignored_events WHERE event_id=?", (event_id,)).fetchone()
        if choice is None or ignored or (reset and event_id <= reset[0]) or not flagged(photo):
            return
        vector = features(photo)[:len(RESCUE_FEATURES)]
        self.db.execute("""INSERT INTO studio_reviews(run_id,asset_id,digest,choice,baseline,features,version)
                           VALUES (?,?,?,?,?,?,?)""",
                        (run_id, photo["asset_id"], digest(photo), choice, photo["decision"]["auto_keep"],
                         json.dumps(vector, allow_nan=False), VERSION))

    def choose_pair(self, run_id, scene, winner_id, other_id, reason="preference"):
        if not scene or winner_id == other_id or reason not in REASONS:
            raise ValueError("Cần chọn hai ảnh khác nhau và lý do hợp lệ.")
        with atomic_write(self.db):
            self._require_learning(run_id)
            rows = self.db.execute("""SELECT payload_json FROM run_photo_snapshots
                                      WHERE run_id=? AND asset_id IN (?,?)""", (run_id, winner_id, other_id))
            photos = sorted((json.loads(row[0]) for row in rows), key=lambda p: digest(p) or "")
            if len(photos) != 2 or any(scene_id(p) != scene for p in photos):
                raise ValueError("Hai ảnh phải thuộc cùng một cảnh đã lưu.")
            left, right = photos
            if any(not digest(p) or p["status"] != "OK" for p in photos) or digest(left) == digest(right):
                raise ValueError("Cần hai ảnh khác nội dung có số đo đã xác minh.")
            if reason != "donor" and not all(eligible(p) for p in photos):
                raise ValueError("Ảnh nguồn ghép hoặc số đo cũ không dùng để học bố cục.")
            values = difference(features(left), features(right))
            self.db.execute("""INSERT INTO studio_pairs(run_id,scene,left_id,right_id,left_key,right_key,choice,
                               baseline,reason,features,version) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                            (run_id, scene, left["asset_id"], right["asset_id"],
                             digest(left), digest(right), left["asset_id"] == winner_id,
                             machine_order(left) < machine_order(right), reason, json.dumps(values), VERSION))

    def undo_pair(self, run_id, scene):
        with atomic_write(self.db):
            self._require_learning(run_id)
            cursor = self.db.execute("""DELETE FROM studio_pairs WHERE seq=(
                        SELECT max(seq) FROM studio_pairs WHERE run_id=? AND scene=?)""", (run_id, scene))
            return bool(cursor.rowcount)

    def evaluate(self, genre=None):
        if genre is not None and genre not in GENRES:
            raise ValueError("Thể loại ảnh chưa được hỗ trợ.")
        kind = genre or "rescue"
        with atomic_write(self.db):
            if genre:
                rows = self.db.execute("""SELECT p.left_key,p.right_key,s.shoot,p.features,p.choice,p.baseline,
                        CASE WHEN json_extract(l.payload_json,'$.quality_evidence.merge_protected')
                        OR json_extract(h.payload_json,'$.quality_evidence.merge_protected') THEN 'donor' ELSE p.reason END
                        FROM studio_pairs p JOIN session_catalog r USING(run_id)
                        JOIN studio_shoots s USING(project_id)
                        JOIN run_photo_snapshots l ON l.run_id=p.run_id AND l.asset_id=p.left_id
                        JOIN run_photo_snapshots h ON h.run_id=p.run_id AND h.asset_id=p.right_id
                        LEFT JOIN studio_genres g ON g.run_id=p.run_id AND p.scene=g.scene
                        WHERE COALESCE(g.genre,'formal')=? AND p.version=? ORDER BY p.seq""", (genre, VERSION))
                # A later 'donor only' choice supersedes an earlier preference
                # for the same pair. Undo restores the prior explicit event.
                history = list(rows)
                latest = {(a,b): reason for a,b,_,_,_,_,reason in history}
                votes = [Vote((a,b), shoot, json.loads(x), bool(c), bool(base))
                         for a,b,shoot,x,c,base,reason in history
                         if reason != "donor" and latest[a,b] != "donor"]
            else:
                rows = self.db.execute("""SELECT p.digest,s.shoot,p.features,p.choice,p.baseline
                        FROM studio_reviews p JOIN session_catalog r USING(run_id)
                        JOIN studio_shoots s USING(project_id)
                        JOIN run_photo_snapshots a ON a.run_id=p.run_id AND a.asset_id=p.asset_id
                        WHERE p.version=? AND NOT COALESCE(json_extract(a.payload_json,
                           '$.quality_evidence.merge_protected'),0) ORDER BY p.seq""", (VERSION,))
                votes = [Vote((a,), shoot, json.loads(x), bool(c), bool(base)) for a,shoot,x,c,base in rows]
            old = self.db.execute("SELECT active FROM studio_gates WHERE kind=?", (kind,)).fetchone()
            report = evaluate(votes, paired=bool(genre), previously_active=bool(old and old[0]),
                              shared_files=self._shared_files())
            self.db.execute("INSERT OR REPLACE INTO studio_gates VALUES(?,?)", (kind, report.active))
            return report

    def rescue(self, photos, settings, report):
        if not self.enabled(settings) or not report.active:
            return []
        suggestions = []
        for photo in photos:
            d = photo["decision"]
            if not flagged(photo) or d["auto_keep"] or d["override"] is not None:
                continue
            x = features(photo)[:len(RESCUE_FEATURES)]
            score = report.model.probability(x)
            if score >= .5:
                suggestions.append((photo, score, report.model.explain(x)))
        return sorted(suggestions, key=lambda item: (-item[1], item[0]["asset_id"]))

    def rank_scene(self, photos, settings, report):
        ordered = sorted(photos, key=machine_order)
        if not self.enabled(settings) or not report.active:
            return ordered
        # Only unreviewed, eligible suggestions can move. Average the pairwise
        # log-odds vs all comparable peers in O(features * scene size).
        slots = [i for i,p in enumerate(ordered) if eligible(p) and p["decision"]["override"] is None]
        values = [features(ordered[i]) for i in slots]
        if len(slots) < 2:
            return ordered
        columns = [[v for v in column if v is not None] for column in zip(*values)]
        means = [mean(col) if col else 0. for col in columns]
        weights = [len(col) * w / scale for col,w,scale in
                   zip(columns, report.model.weights, report.model.scale, strict=True)]
        scores = [sum(w*(v-m) for v,m,w in zip(row, means, weights) if v is not None) for row in values]
        ranked = [ordered[i] for _,i in sorted(zip(scores, slots), key=lambda row: -row[0])]
        for position, photo in zip(slots, ranked):
            ordered[position] = photo
        return ordered

    def _shared_files(self):
        return self.db.execute("""WITH membership AS (
                        SELECT DISTINCT m.digest,s.shoot FROM studio_members m JOIN session_catalog r USING(run_id)
                        JOIN studio_shoots s USING(project_id))
                        SELECT digest,shoot FROM membership WHERE digest IN
                        (SELECT digest FROM membership GROUP BY digest HAVING count(*)>1)""")

    def pitch_report(self):
        from .pitch import calibrate
        with atomic_write(self.db):
            rows = self.db.execute("""SELECT e.digest,e.face_id,s.shoot,e.pitch,e.down
                       FROM studio_eye_corrections e JOIN session_catalog r USING(run_id)
                       JOIN studio_shoots s USING(project_id) ORDER BY e.seq""")
            return calibrate(rows, self._shared_files())

    def for_new_analysis(self, settings):
        from dataclasses import replace
        threshold = None
        if settings.workflow_version >= 3 and settings.learn_preferences:
            threshold = self.pitch_report().threshold
        return replace(settings, studio_pitch_deg=threshold)

    def last_eye(self, run_id, asset_id, face_id):
        row = self.db.execute("""SELECT seq,down FROM studio_eye_corrections WHERE run_id=?
                  AND asset_id=? AND face_id=? ORDER BY seq DESC LIMIT 1""",
                              (run_id, asset_id, face_id)).fetchone()
        return (row[0], bool(row[1])) if row else (0, None)

    def correct_eye(self, run_id, asset_id, face_id, down, *, photo_revision, expected_event):
        from .pitch import measured_pitch
        if down is not None and type(down) is not bool:
            raise ValueError("Chọn một nhãn mắt hợp lệ.")
        with atomic_write(self.db):
            settings = self._require_learning(run_id)
            row = self.db.execute("SELECT payload_json FROM run_photo_snapshots WHERE run_id=? AND asset_id=?",
                                  (run_id, asset_id)).fetchone()
            photo = json.loads(row[0]) if row else None
            prior, _ = self.last_eye(run_id, asset_id, face_id)
            if not photo or photo["decision"]["revision"] != photo_revision or prior != expected_event:
                raise ValueError("Ảnh hoặc nhãn đã thay đổi. Mở lại hồ sơ để làm mới.")
            if down is None:
                if not prior:
                    raise ValueError("Chưa có nhãn mắt để hoàn tác.")
                self.db.execute("DELETE FROM studio_eye_corrections WHERE seq=?", (prior,))
                return
            matches = [f for f in photo.get("face_evidence", {}).get("face_observations", ())
                       if f.get("face_id") == face_id]
            pitch = measured_pitch(matches[0]) if len(matches) == 1 else None
            if (pitch is None or not digest(photo) or photo["status"] != "OK" or
                    "METRICS_CACHE_STALE_REANALYZE" in photo.get("diagnostics", ()) or
                    settings.get("eye_sensitivity", 67) == 0):
                raise ValueError("Thiếu số đo góc cúi hoặc crop rõ của cả hai mắt.")
            self.db.execute("""INSERT INTO studio_eye_corrections(run_id,asset_id,digest,face_id,
                            photo_revision,pitch,down) VALUES(?,?,?,?,?,?,?)""",
                            (run_id, asset_id, digest(photo), face_id, photo_revision, pitch, down))

    def reset(self):
        with atomic_write(self.db):
            # Undoing an old review must never repopulate a forgotten profile.
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='ui_review_history'").fetchone():
                self.db.execute("""INSERT OR REPLACE INTO studio_reset_cursor
                                   SELECT 1,COALESCE(max(id),0) FROM ui_review_history""")
            for table in ("studio_reviews", "studio_pairs", "studio_shoots", "studio_members", "studio_genres", "studio_gates", "studio_eye_corrections", "studio_ignored_events"):
                self.db.execute("DELETE FROM " + table)
