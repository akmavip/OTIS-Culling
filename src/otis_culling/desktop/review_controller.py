"""CM05: SQLite-backed user review actions with atomic batch undo/redo.

The history is an event ledger; asset content is never modified. Existing
single-image history is migrated in place and remains undoable.
"""
from __future__ import annotations

from contextlib import closing
from itertools import groupby
import json
from pathlib import Path
import sqlite3
from typing import Collection, Iterable

from ..storage.transactions import atomic_write

ReviewChange = tuple[str, bool | None, bool]


class ReviewHistory:
    def __init__(self, path: Path, *, connection: sqlite3.Connection | None = None):
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        self._owns_connection = connection is None
        self.connection = connection or sqlite3.connect(destination, timeout=5.0, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA busy_timeout=5000")
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS ui_review_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                asset_id TEXT NOT NULL,
                before_json TEXT NOT NULL,
                after_json TEXT NOT NULL,
                applied INTEGER NOT NULL DEFAULT 1 CHECK(applied IN (0,1))
            )
        """)
        names = {r["name"] for r in self.connection.execute(
            "PRAGMA table_info(ui_review_history)"
        )}
        if "batch_id" not in names:
            self.connection.execute(
                "ALTER TABLE ui_review_history ADD COLUMN batch_id INTEGER"
            )
        if "run_id" not in names:
            self.connection.execute("ALTER TABLE ui_review_history ADD COLUMN run_id TEXT")
        self.connection.execute(
            "UPDATE ui_review_history SET batch_id=id WHERE batch_id IS NULL"
        )
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_ui_history_batch "
            "ON ui_review_history(batch_id,applied)"
        )
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS ui_review_merge(
                batch_id INTEGER PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES session_catalog(run_id) ON DELETE CASCADE,
                before_json TEXT NOT NULL,
                after_json TEXT NOT NULL
            )
        """)
        self._merge = None
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS ui_review_current(
                asset_id TEXT PRIMARY KEY,
                override_json TEXT NOT NULL
            )
        """)
        # Upgrade the existing history-only database without deleting events.
        if not self.connection.execute(
            "SELECT 1 FROM ui_review_current LIMIT 1"
        ).fetchone():
            for row in self.connection.execute(
                "SELECT asset_id,after_json FROM ui_review_history "
                "WHERE applied=1 ORDER BY id"
            ).fetchall():
                self.connection.execute(
                    "INSERT INTO ui_review_current(asset_id,override_json) "
                    "VALUES(?,?) ON CONFLICT(asset_id) DO UPDATE SET "
                    "override_json=excluded.override_json",
                    (row["asset_id"],row["after_json"])
                )

    def import_previous(self, path: Path):
        """Import historical event IDs, undo cursor and current choices atomically."""
        if not path.is_file():
            return
        db = self.connection
        with atomic_write(db):
            db.execute("CREATE TABLE IF NOT EXISTS ui_migrations (name TEXT PRIMARY KEY)")
            marker = "review_actions_to_sessions_v1"
            if db.execute("SELECT 1 FROM ui_migrations WHERE name=?", (marker,)).fetchone():
                return
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source:
                source.execute("BEGIN")
                cols = {row[1] for row in source.execute("PRAGMA table_info(ui_review_history)")}
                batch = "COALESCE(batch_id,id)" if "batch_id" in cols else "id"
                rows = source.execute(
                    f"SELECT id,asset_id,before_json,after_json,applied,{batch} "
                    "FROM ui_review_history ORDER BY id"
                )
                db.executemany(
                    "INSERT INTO ui_review_history(id,asset_id,before_json,after_json,applied,batch_id)"
                    " VALUES(?,?,?,?,?,?)", rows
                )
                current_exists = source.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ui_review_current'"
                ).fetchone()
                if current_exists:
                    current = source.execute("SELECT asset_id,override_json FROM ui_review_current")
                else:
                    current = source.execute(
                        "SELECT asset_id,after_json FROM ui_review_history WHERE applied=1 ORDER BY id"
                    )
                db.executemany(
                    "INSERT INTO ui_review_current(asset_id,override_json) VALUES(?,?) "
                    "ON CONFLICT(asset_id) DO UPDATE SET override_json=excluded.override_json", current
                )
            db.execute("INSERT INTO ui_migrations(name) VALUES(?)", (marker,))

    def import_legacy(self, legacy: dict[str,bool]) -> int:
        """Migrate old JSON only for assets with no SQLite history/state."""
        imported=0
        db=self.connection
        with atomic_write(db):
            for asset,value in sorted(legacy.items()):
                if not isinstance(asset,str) or not isinstance(value,bool):
                    continue
                existing=db.execute(
                    "SELECT 1 FROM ui_review_current WHERE asset_id=?", (asset,)
                ).fetchone()
                seen=db.execute(
                    "SELECT 1 FROM ui_review_history WHERE asset_id=? LIMIT 1",
                    (asset,)
                ).fetchone()
                if existing or seen:
                    continue
                db.execute(
                    "INSERT INTO ui_review_current(asset_id,override_json) VALUES(?,?)",
                    (asset,json.dumps(value))
                )
                imported+=1
        return imported

    def current_overrides(self, asset_ids):
        overrides = {}
        ids = list(asset_ids)
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = self.connection.execute(
                f"SELECT asset_id, override_json FROM ui_review_current WHERE asset_id IN ({placeholders})",
                batch,
            )
            overrides.update((row["asset_id"], json.loads(row["override_json"])) for row in rows)
        return overrides

    def current_override(self,asset_id:str)->bool|None:
        row=self.connection.execute(
            "SELECT override_json FROM ui_review_current WHERE asset_id=?",
            (asset_id,)
        ).fetchone()
        return json.loads(row["override_json"]) if row is not None else None

    def record(self, asset_id: str, before: bool | None, after: bool):
        self.record_many([(asset_id, before, after)])

    def take_merge(self):
        merge, self._merge = self._merge, None
        return merge

    def record_many(self, changes: Iterable[ReviewChange], *, run_id: str | None = None,
                    legacy_asset_ids: Collection[str] | None = None, merge: dict | None = None):
        self._merge = None
        entries = tuple(changes)
        if merge is not None and not run_id:
            raise ValueError("MERGE_REVIEW_REQUIRES_SAVED_RUN")
        if not entries:
            raise ValueError("EMPTY_REVIEW_BATCH")
        if len(set(c[0] for c in entries)) != len(entries):
            raise ValueError("DUPLICATE_REVIEW_ASSET")
        if any(not asset or before not in (None, True, False)
               or after not in (True, False)
               for asset,before,after in entries):
            raise ValueError("INVALID_REVIEW_CHANGE")
        db = self.connection
        with atomic_write(db):
            batch_id = int(db.execute(
                "SELECT COALESCE(MAX(batch_id),0)+1 FROM ui_review_history"
            ).fetchone()[0])
            superseded = list(self._eligible_batches(False, run_id or "", legacy_asset_ids))
            db.executemany(
                "DELETE FROM ui_review_merge WHERE batch_id=?",
                [(old,) for old in superseded],
            )
            db.executemany(
                "DELETE FROM ui_review_history WHERE batch_id=?",
                [(batch_id,) for batch_id in superseded],
            )
            db.executemany(
                "INSERT INTO ui_review_history"
                "(asset_id,before_json,after_json,applied,batch_id,run_id) "
                "VALUES(?,?,?,1,?,?)",
                [(asset, json.dumps(before), json.dumps(after), batch_id, run_id)
                 for asset,before,after in entries],
            )
            db.executemany(
                "INSERT INTO ui_review_current(asset_id,override_json) "
                "VALUES(?,?) ON CONFLICT(asset_id) DO UPDATE SET "
                "override_json=excluded.override_json",
                [(asset,json.dumps(after)) for asset,_,after in entries]
            )
            if merge is not None:
                db.execute(
                    "INSERT INTO ui_review_merge(batch_id,run_id,before_json,after_json) VALUES(?,?,?,?)",
                    (batch_id, run_id, json.dumps(merge["before"]), json.dumps(merge["after"])),
                )
                self._merge = merge["before"], merge["after"]

    def undo(self, *, run_id: str | None = None,
             legacy_asset_ids: Collection[str] | None = None):
        return self._step(undo=True, run_id=run_id, legacy_asset_ids=legacy_asset_ids)

    def pending_merge_redo(self, *, run_id: str, legacy_asset_ids: Collection[str]):
        batch_id = next(self._eligible_batches(False, run_id, legacy_asset_ids), None)
        row = self.connection.execute(
            "SELECT after_json FROM ui_review_merge WHERE batch_id=? AND run_id=?", (batch_id, run_id),
        ).fetchone()
        return (batch_id, tuple(sorted(json.loads(row[0])))) if row is not None else None

    def redo(self, *, run_id: str | None = None,
             legacy_asset_ids: Collection[str] | None = None):
        return self._step(undo=False, run_id=run_id, legacy_asset_ids=legacy_asset_ids)

    def _eligible_batches(self, applied: bool, run_id: str | None,
                          legacy_asset_ids: Collection[str] | None):
        direction = "DESC" if applied else "ASC"
        rows = self.connection.execute(
            "SELECT batch_id,run_id,asset_id FROM ui_review_history WHERE applied=? "
            "AND (? IS NULL OR run_id IS NULL OR run_id=?) "
            f"ORDER BY batch_id {direction}", (int(applied), run_id, run_id)
        )
        for batch_id, rows_in_batch in groupby(rows, key=lambda row: row["batch_id"]):
            # A run-less action belongs to the current view only if the whole batch is present.
            if legacy_asset_ids is None or all(
                row["run_id"] is not None or row["asset_id"] in legacy_asset_ids
                for row in rows_in_batch
            ):
                yield batch_id

    def _step(self, *, undo: bool, run_id: str | None,
              legacy_asset_ids: Collection[str] | None):
        self._merge = None
        db = self.connection
        with atomic_write(db):
            batch_id = next(self._eligible_batches(undo, run_id, legacy_asset_ids), None)
            if batch_id is None:
                return None
            rows = db.execute(
                "SELECT asset_id,before_json,after_json FROM ui_review_history "
                "WHERE batch_id=? ORDER BY id",
                (batch_id,)
            ).fetchall()
            values = [
                (row["asset_id"],
                 json.loads(row["before_json"] if undo else row["after_json"]))
                for row in rows
            ]
            db.execute(
                "UPDATE ui_review_history SET applied=? WHERE batch_id=?",
                (0 if undo else 1, batch_id)
            )
            db.executemany(
                "INSERT INTO ui_review_current(asset_id,override_json) "
                "VALUES(?,?) ON CONFLICT(asset_id) DO UPDATE SET "
                "override_json=excluded.override_json",
                [(asset,json.dumps(value)) for asset,value in values]
            )
            merge = db.execute(
                "SELECT before_json,after_json FROM ui_review_merge WHERE batch_id=?",
                (batch_id,),
            ).fetchone()
            if merge is not None:
                before, after = (json.loads(value) for value in merge)
                self._merge = (after, before) if undo else (before, after)
            return values[0] if len(values) == 1 else values

    def can_undo(self, *, run_id: str | None = None,
                 legacy_asset_ids: Collection[str] | None = None) -> bool:
        return next(self._eligible_batches(True, run_id, legacy_asset_ids), None) is not None

    def can_redo(self, *, run_id: str | None = None,
                 legacy_asset_ids: Collection[str] | None = None) -> bool:
        return next(self._eligible_batches(False, run_id, legacy_asset_ids), None) is not None

    def close(self):
        if self._owns_connection:
            self.connection.close()
