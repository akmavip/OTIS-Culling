"""CM05: transactionally persisted manual review, batch actions and undo/redo."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
from typing import Iterable

from .contracts import DecisionRecord, DecisionSnapshot, DecisionValue
from ..storage.repository import ProjectRepository, StaleRevisionError


def _payload(record: DecisionRecord) -> dict:
    return {
        "auto": record.auto_decision.value,
        "manual": record.manual_override.value if record.manual_override is not None else None,
        "issues": sorted(record.issues),
        "reasons": list(record.reason_codes),
    }


def _from_payload(run_id: str, asset_id: str, payload: dict) -> DecisionRecord:
    return DecisionRecord(
        run_id=run_id, asset_id=asset_id,
        auto_decision=DecisionValue(payload["auto"]),
        manual_override=(DecisionValue(payload["manual"])
                         if payload["manual"] is not None else None),
        issues=frozenset(payload["issues"]),
        reason_codes=tuple(payload["reasons"]),
    )


class DecisionService:
    """All mutations occur on the repository owner's SQLite connection.

    Actions store full before/after decision state, not only the boolean
    override, so undo restores issue evidence and auto recommendations too.
    """

    def __init__(self, repository: ProjectRepository):
        self.repo = repository
        # Idempotent additive schema; compatible with already deployed v1 DB.
        repository.connection.execute("""
            CREATE TABLE IF NOT EXISTS review_actions (
              action_id INTEGER PRIMARY KEY AUTOINCREMENT,
              run_id TEXT NOT NULL REFERENCES runs(run_id),
              before_json TEXT NOT NULL,
              after_json TEXT NOT NULL,
              applied INTEGER NOT NULL DEFAULT 1 CHECK(applied IN (0,1)),
              created_at_utc TEXT NOT NULL
            )
        """)
        repository.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_review_actions_run "
            "ON review_actions(run_id,action_id)"
        )

    def override(self, run_id: str, asset_id: str, value: DecisionValue,
                 reason: str = "USER_REVIEW",
                 expected_revision: int | None = None) -> DecisionSnapshot:
        return self.override_many(run_id, [asset_id], value,
                                  reason=reason, expected_revision=expected_revision)

    def override_many(self, run_id: str, asset_ids: Iterable[str],
                      value: DecisionValue, reason: str = "USER_REVIEW",
                      expected_revision: int | None = None) -> DecisionSnapshot:
        choice = DecisionValue(value)
        if choice not in (DecisionValue.KEEP, DecisionValue.REJECT):
            raise ValueError("MANUAL_DECISION_MUST_BE_KEEP_OR_REJECT")
        ids = list(dict.fromkeys(asset_ids))
        if not ids:
            raise ValueError("EMPTY_BATCH")
        with self.repo._write() as db:
            revision = self.repo._version(run_id)
            if expected_revision is not None and revision != expected_revision:
                raise StaleRevisionError(
                    f"STALE_DECISION_REVISION:{expected_revision}!={revision}"
                )
            for asset_id in ids:
                self.repo._ensure_asset(run_id, asset_id)
            snapshot = self.repo.get_snapshot(run_id)
            records = {rec.asset_id: rec for rec in snapshot.decisions}
            before = {asset_id: _payload(records[asset_id]) for asset_id in ids}
            after = {
                asset_id: _payload(replace(records[asset_id], manual_override=choice))
                for asset_id in ids
            }
            db.execute("DELETE FROM review_actions WHERE run_id=? AND applied=0", (run_id,))
            next_revision = revision + 1
            for asset_id in ids:
                self.repo._write_decision_locked(
                    _from_payload(run_id, asset_id, after[asset_id]), next_revision
                )
            db.execute(
                "INSERT INTO review_actions"
                "(run_id,before_json,after_json,applied,created_at_utc)"
                " VALUES(?,?,?,?,?)",
                (run_id, json.dumps(before, sort_keys=True),
                 json.dumps(after, sort_keys=True), 1,
                 datetime.now(timezone.utc).isoformat()),
            )
            db.execute("UPDATE runs SET revision=?,updated_at_utc=? WHERE run_id=?",
                       (next_revision, datetime.now(timezone.utc).isoformat(), run_id))
        return self.repo.get_snapshot(run_id)

    def _navigate(self, run_id: str, *, redo: bool) -> DecisionSnapshot | None:
        with self.repo._write() as db:
            self.repo._version(run_id)
            if redo:
                action = db.execute(
                    "SELECT * FROM review_actions WHERE run_id=? AND applied=0 "
                    "ORDER BY action_id ASC LIMIT 1", (run_id,)
                ).fetchone()
            else:
                action = db.execute(
                    "SELECT * FROM review_actions WHERE run_id=? AND applied=1 "
                    "ORDER BY action_id DESC LIMIT 1", (run_id,)
                ).fetchone()
            if action is None:
                return None
            states = json.loads(action["after_json"] if redo else action["before_json"])
            revision = self.repo._version(run_id) + 1
            for asset_id, payload in states.items():
                self.repo._ensure_asset(run_id, asset_id)
                self.repo._write_decision_locked(
                    _from_payload(run_id, asset_id, payload), revision
                )
            db.execute("UPDATE review_actions SET applied=? WHERE action_id=?",
                       (int(redo), action["action_id"]))
            db.execute("UPDATE runs SET revision=?,updated_at_utc=? WHERE run_id=?",
                       (revision, datetime.now(timezone.utc).isoformat(), run_id))
        return self.repo.get_snapshot(run_id)

    def undo(self, run_id: str) -> DecisionSnapshot | None:
        return self._navigate(run_id, redo=False)

    def redo(self, run_id: str) -> DecisionSnapshot | None:
        return self._navigate(run_id, redo=True)
