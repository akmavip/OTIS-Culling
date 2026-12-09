"""Project-local aggregates of committed manual choices. Never used by the ranking engine."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import sqlite3

from ..storage.transactions import atomic_write


# Persist only approved categorical features. Runtime diagnostic strings and
# future issue types do not become learned metadata implicitly.
PROFILE_ISSUES = frozenset({
    "DUPLICATE", "BLUR", "BLUR_SUSPECTED_GLOBAL", "EYES_CLOSED",
    "HEAD_DOWN_EYE", "DARK_IMAGE", "UNREADABLE", "RAW_UNSUPPORTED",
})


@dataclass(frozen=True)
class PreferenceProfile:
    project_id: str
    reviewed_count: int
    kept: int
    rejected: int
    issue_counts: dict[str, dict[str, int]]


class PreferenceService:
    def __init__(self, connection: sqlite3.Connection):
        from .studio import StudioPreferences
        self.db = connection
        self.studio = StudioPreferences(connection)
        with atomic_write(self.db):
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS local_preference_votes(
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES session_catalog(run_id) ON DELETE CASCADE,
                    asset_id TEXT NOT NULL, asset_key TEXT NOT NULL, revision INTEGER NOT NULL,
                    choice INTEGER CHECK(choice IN (0,1)), issues_json TEXT NOT NULL,
                    UNIQUE(run_id,asset_id))
            """)
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS local_preference_profiles(
                    project_id TEXT PRIMARY KEY, kept INTEGER NOT NULL, rejected INTEGER NOT NULL,
                    issues_json TEXT NOT NULL)
            """)

    def project_for_run(self, run_id: str) -> str:
        row = self.db.execute("SELECT project_id FROM session_catalog WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError("RUN_NOT_FOUND")
        return row[0]

    def get(self, project_id: str) -> PreferenceProfile | None:
        row = self.db.execute(
            "SELECT kept,rejected,issues_json FROM local_preference_profiles WHERE project_id=?",
            (project_id,),
        ).fetchone()
        if row is None:
            return None
        kept, rejected, issues = row
        return PreferenceProfile(project_id, kept + rejected, kept, rejected, json.loads(issues))

    def get_for_run(self, run_id: str) -> PreferenceProfile | None:
        return self.get(self.project_for_run(run_id))

    def reset(self, project_id: str):
        with atomic_write(self.db):
            self.db.execute("""
                DELETE FROM local_preference_votes WHERE run_id IN
                (SELECT run_id FROM session_catalog WHERE project_id=?)
            """, (project_id,))
            self.db.execute("DELETE FROM local_preference_profiles WHERE project_id=?", (project_id,))

    def reset_for_run(self, run_id: str):
        with atomic_write(self.db):
            self.reset(self.project_for_run(run_id))

    def _observe_manual_batch(self, run_id: str, changed: list[dict]):
        """Called only inside the catalog's write transaction, after revision checks."""
        row = self.db.execute("SELECT settings_json FROM session_catalog WHERE run_id=?", (run_id,)).fetchone()
        settings = json.loads(row[0]) if row and row[0] else {}
        if settings.get("learn_preferences") is not True:
            if settings.get("workflow_version", 2) >= 3:
                for photo in changed:
                    self.studio.ignore_review(run_id, photo["asset_id"])
            return
        if not self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ui_review_history'"
        ).fetchone():
            return
        self.db.execute("""CREATE INDEX IF NOT EXISTS idx_preference_manual_evidence
                        ON ui_review_history(run_id,asset_id,applied,id)""")
        recorded = False
        for photo in changed:
            if photo["status"] != "OK":
                continue
            asset_id, decision = photo["asset_id"], photo["decision"]
            # A carried global override or an automatic decision is insufficient.
            # Undo may remove the last applied manual decision in this run.
            applied = self.db.execute("""
                SELECT after_json,id FROM ui_review_history
                WHERE run_id=? AND asset_id=? AND applied=1 ORDER BY id DESC LIMIT 1
            """, (run_id, asset_id)).fetchone()
            if self.studio.enabled(settings):
                choice = json.loads(applied[0]) if applied else None
                if type(choice) is not bool or choice is not decision["override"]:
                    choice = None
                self.studio.observe(run_id, photo, choice, settings, applied[1] if applied else 0)
                continue
            previous = self.db.execute("""
                SELECT revision FROM local_preference_votes WHERE run_id=? AND asset_id=?
            """, (run_id, asset_id)).fetchone()
            if previous and decision["revision"] <= previous[0]:
                continue
            choice = json.loads(applied[0]) if applied else None
            if type(choice) is not bool or choice is not decision["override"]:
                if not previous:
                    continue
                choice = None
            primary = photo["primary"]
            identity = (primary["role"], primary["relative"],
                        (primary.get("analysis_fingerprint") or {}).get("sha256"))
            asset_key = sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
            # Replacing the contribution gives a real new user action a strictly
            # increasing sequence, even when older runs are reopened and reviewed.
            self.db.execute("DELETE FROM local_preference_votes WHERE run_id=? AND asset_id=?", (run_id, asset_id))
            self.db.execute("""
                INSERT INTO local_preference_votes(run_id,asset_id,asset_key,revision,choice,issues_json)
                VALUES(?,?,?,?,?,?)
            """, (run_id, asset_id, asset_key, decision["revision"], choice,
                  json.dumps(sorted(PROFILE_ISSUES.intersection(decision["issues"])))))
            recorded = True
        if recorded:
            self.update_from_verified_manual_decisions(run_id)

    def update_from_verified_manual_decisions(self, run_id: str) -> PreferenceProfile | None:
        """Rebuild from accepted contributions; reset or opted-out history is never replayed."""
        with atomic_write(self.db):
            project_id = self.project_for_run(run_id)
            return self._refresh_project(project_id)

    def _refresh_project(self, project_id: str) -> PreferenceProfile | None:
        # A rescan at a relinked root can assign a different asset_id to the
        # same relative file. Only its most recent active contribution counts.
        rows = self.db.execute("""
            WITH ranked AS (
                SELECT v.choice,v.issues_json,row_number() OVER
                    (PARTITION BY v.asset_key ORDER BY v.sequence DESC) AS ordering
                FROM local_preference_votes v JOIN session_catalog r USING(run_id)
                WHERE r.project_id=? AND v.choice IS NOT NULL)
            SELECT choice,issues_json FROM ranked WHERE ordering=1
        """, (project_id,))
        kept = rejected = 0
        issues = {}
        for choice, codes in rows:
            if choice:
                kept += 1
            else:
                rejected += 1
            for code in json.loads(codes):
                counts = issues.setdefault(code, {"kept": 0, "rejected": 0})
                counts["kept" if choice else "rejected"] += 1
        if not kept and not rejected:
            self.db.execute("DELETE FROM local_preference_profiles WHERE project_id=?", (project_id,))
            return None
        self.db.execute("""
            INSERT INTO local_preference_profiles(project_id,kept,rejected,issues_json) VALUES(?,?,?,?)
            ON CONFLICT(project_id) DO UPDATE SET
                kept=excluded.kept,rejected=excluded.rejected,issues_json=excluded.issues_json
        """, (project_id, kept, rejected, json.dumps(issues, sort_keys=True)))
        return PreferenceProfile(project_id, kept + rejected, kept, rejected, issues)
