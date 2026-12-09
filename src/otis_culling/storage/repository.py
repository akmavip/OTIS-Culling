"""CM02: local SQLite WAL project and atomic decision persistence.

No source image write operations. Use legacy_overrides to import older
manual_overrides.json without deleting or overwriting it.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from collections import Counter
import json
import sqlite3
from typing import Iterator
from uuid import uuid4

from ..domain.contracts import (
    CullingRun, DecisionOrigin, DecisionRecord, DecisionSnapshot, DecisionValue,
    RunState, SourceRoot, SourceRoots,
)
from ..domain.settings import CullingSettings, serialize_settings, validate_settings


class StaleRevisionError(RuntimeError):
    pass


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


class ProjectRepository:
    """One connection per UI-thread owner; workers enqueue events for this owner."""

    def __init__(self, db_path: Path, connection: sqlite3.Connection):
        self.db_path = db_path
        self.connection = connection

    @classmethod
    def open(cls, db_path: Path) -> "ProjectRepository":
        destination = Path(db_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(destination), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current > 1:
            conn.close()
            raise RuntimeError(f"UNSUPPORTED_DB_SCHEMA:{current}")
        try:
            if current == 0:
                sql = (Path(__file__).parent / "migrations" / "0001.sql").read_text(encoding="utf-8")
                conn.executescript(sql)
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) != 1:
                raise RuntimeError("SCHEMA_MIGRATION_NOT_COMMITTED")
        except Exception:
            conn.close()
            raise
        return cls(destination, conn)

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "ProjectRepository":
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        db = self.connection
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        else:
            db.execute("COMMIT")

    def create_run(
        self,
        roots: SourceRoots,
        settings: CullingSettings,
        *,
        project_id: str | None = None,
    ) -> CullingRun:
        source_roots = [r for r in (roots.jpg_root, roots.raw_root) if r is not None]
        if not source_roots:
            raise ValueError("NO_SOURCE_ROOT")
        if len({r.root_id for r in source_roots}) != len(source_roots):
            raise ValueError("DUPLICATE_ROOT_ID")
        normalized = validate_settings(serialize_settings(settings))
        pid = project_id or str(uuid4())
        rid = str(uuid4())
        at = _utc()
        serialized = json.dumps(serialize_settings(normalized), ensure_ascii=False, sort_keys=True)
        with self._write() as db:
            if project_id is None:
                db.execute(
                    "INSERT INTO projects(project_id,name,settings_json,created_at_utc,updated_at_utc)"
                    " VALUES(?,?,?,?,?)",
                    (pid, source_roots[0].path.name or "Photo Culling", serialized, at, at),
                )
            elif db.execute("SELECT 1 FROM projects WHERE project_id=?", (pid,)).fetchone() is None:
                raise ValueError("PROJECT_NOT_FOUND")
            for root in source_roots:
                if root.kind not in ("JPG", "RAW"):
                    raise ValueError("INVALID_ROOT_KIND")
                root_path = Path(root.path).resolve(strict=True)
                if not root_path.is_dir():
                    raise ValueError("SOURCE_NOT_DIRECTORY")
                found = db.execute(
                    "SELECT project_id,canonical_path,kind FROM source_roots WHERE root_id=?",
                    (root.root_id,),
                ).fetchone()
                if found is not None:
                    if (found["project_id"], found["canonical_path"], found["kind"]) != (
                        pid, str(root_path), root.kind
                    ):
                        raise ValueError("ROOT_ID_COLLISION")
                else:
                    db.execute(
                        "INSERT INTO source_roots(root_id,project_id,canonical_path,kind,scan_recursively)"
                        " VALUES(?,?,?,?,?)",
                        (root.root_id, pid, str(root_path), root.kind, int(root.scan_recursively)),
                    )
            db.execute(
                "INSERT INTO runs(run_id,project_id,generation,state,settings_json,revision,"
                "created_at_utc,updated_at_utc) VALUES(?,?,?,?,?,?,?,?)",
                (rid, pid, 1, RunState.SOURCE_PREVIEW_READY.value, serialized, 0, at, at),
            )
        return CullingRun(
            run_id=rid, project_id=pid, generation=1,
            state=RunState.SOURCE_PREVIEW_READY, roots=roots, settings_json=serialized,
            revision=0, created_at_utc=datetime.fromisoformat(at),
            updated_at_utc=datetime.fromisoformat(at),
        )

    def register_asset(
        self,
        run_id: str,
        asset_id: str,
        root_id: str,
        relative_path: str,
        source_path: Path,
    ) -> None:
        from ..domain.ids import compute_asset_id
        # validate path but retain historical asset_id through compatibility.
        compute_asset_id(root_id, relative_path, "JPG")
        with self._write() as db:
            source = db.execute(
                "SELECT sr.canonical_path,sr.kind FROM source_roots sr JOIN runs r "
                "ON sr.project_id=r.project_id WHERE r.run_id=? AND sr.root_id=?",
                (run_id, root_id),
            ).fetchone()
            if source is None:
                raise ValueError("ROOT_NOT_IN_RUN")
            root_path = Path(source["canonical_path"])
            try:
                canonical = Path(source_path).resolve(strict=True)
            except (OSError, FileNotFoundError) as exc:
                raise ValueError("ASSET_SOURCE_MISSING") from exc
            if not canonical.is_relative_to(root_path):
                raise ValueError("ASSET_OUTSIDE_ROOT")
            if canonical.relative_to(root_path).as_posix().casefold() != relative_path.replace("\\", "/").casefold():
                raise ValueError("ASSET_RELATIVE_PATH_MISMATCH")
            prior = db.execute(
                "SELECT root_id,relative_path,source_path FROM photo_assets WHERE asset_id=?",
                (asset_id,),
            ).fetchone()
            if prior is not None and (
                prior["root_id"], prior["relative_path"], prior["source_path"]
            ) != (root_id, relative_path, str(canonical)):
                raise ValueError("ASSET_ID_COLLISION")
            if prior is None:
                try:
                    db.execute(
                        "INSERT INTO photo_assets(asset_id,root_id,relative_path,normalized_rel,"
                        "source_path,media_type) VALUES(?,?,?,?,?,?)",
                        (asset_id, root_id, relative_path, relative_path.casefold(),
                         str(canonical), source["kind"]),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError("RELATIVE_PATH_COLLISION") from exc
            db.execute(
                "INSERT OR IGNORE INTO run_assets(run_id,asset_id) VALUES(?,?)",
                (run_id, asset_id),
            )

    def asset_count(self, run_id: str) -> int:
        return int(self.connection.execute(
            "SELECT count(*) FROM run_assets WHERE run_id=?", (run_id,)
        ).fetchone()[0])

    def _version(self, run_id: str) -> int:
        row = self.connection.execute(
            "SELECT revision FROM runs WHERE run_id=?", (run_id,)
        ).fetchone()
        if row is None:
            raise ValueError("RUN_NOT_FOUND")
        return int(row["revision"])

    def _ensure_asset(self, run_id: str, asset_id: str) -> None:
        if self.connection.execute(
            "SELECT 1 FROM run_assets WHERE run_id=? AND asset_id=?", (run_id, asset_id)
        ).fetchone() is None:
            raise ValueError("ASSET_NOT_IN_RUN")

    def _write_decision_locked(self, record: DecisionRecord, revision: int) -> None:
        # Caller MUST own a BEGIN IMMEDIATE transaction.
        db = self.connection
        old = db.execute(
            "SELECT * FROM decisions WHERE run_id=? AND asset_id=?",
            (record.run_id, record.asset_id),
        ).fetchone()
        before = dict(old) if old is not None else None
        manual = record.manual_override
        origin = DecisionOrigin.USER if manual is not None else DecisionOrigin.AUTO
        issues = json.dumps(sorted(set(record.issues)), ensure_ascii=False)
        reasons = json.dumps(list(record.reason_codes), ensure_ascii=False)
        at = _utc()
        params = (
            record.run_id, record.asset_id, record.auto_decision.value,
            manual.value if manual is not None else None, record.effective_decision.value,
            issues, reasons, revision, at,
        )
        db.execute(
            "INSERT INTO decisions(run_id,asset_id,auto_decision,manual_override,"
            "effective_decision,issue_tags_json,reasons_json,revision,updated_at_utc)"
            " VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(run_id,asset_id) DO UPDATE SET"
            " auto_decision=excluded.auto_decision,manual_override=excluded.manual_override,"
            " effective_decision=excluded.effective_decision,issue_tags_json=excluded.issue_tags_json,"
            " reasons_json=excluded.reasons_json,revision=excluded.revision,"
            " updated_at_utc=excluded.updated_at_utc",
            params,
        )
        db.execute(
            "INSERT INTO decision_history(event_id,run_id,asset_id,before_json,after_json,"
            "run_revision,created_at_utc) VALUES(?,?,?,?,?,?,?)",
            (str(uuid4()), record.run_id, record.asset_id,
             json.dumps(before, ensure_ascii=False) if before is not None else None,
             json.dumps({
                 "auto_decision": record.auto_decision.value,
                 "manual_override": manual.value if manual is not None else None,
                 "effective_decision": record.effective_decision.value,
                 "issues": sorted(record.issues),
                 "reasons": list(record.reason_codes),
                 "origin": origin.value,
             }, ensure_ascii=False),
             revision, at),
        )

    def store_decision(
        self, record: DecisionRecord, expected_revision: int
    ) -> DecisionSnapshot:
        with self._write() as db:
            current = self._version(record.run_id)
            if current != expected_revision:
                raise StaleRevisionError(f"STALE_DECISION_REVISION:{expected_revision}!={current}")
            self._ensure_asset(record.run_id, record.asset_id)
            if record.manual_override == DecisionValue.PENDING:
                raise ValueError("INVALID_MANUAL_PENDING")
            self._write_decision_locked(record, current + 1)
            db.execute(
                "UPDATE runs SET revision=?, updated_at_utc=? WHERE run_id=?",
                (current + 1, _utc(), record.run_id),
            )
        return self.get_snapshot(record.run_id)

    def get_snapshot(self, run_id: str) -> DecisionSnapshot:
        revision = self._version(run_id)
        rows = self.connection.execute(
            "SELECT ra.asset_id, d.auto_decision,d.manual_override,d.issue_tags_json,"
            "d.reasons_json,d.revision,d.updated_at_utc FROM run_assets ra "
            "LEFT JOIN decisions d ON d.asset_id=ra.asset_id AND d.run_id=ra.run_id "
            "WHERE ra.run_id=? ORDER BY ra.asset_id",
            (run_id,),
        ).fetchall()
        records: list[DecisionRecord] = []
        counts: Counter[str] = Counter()
        issues: Counter[str] = Counter()
        for row in rows:
            auto = DecisionValue(row["auto_decision"]) if row["auto_decision"] else DecisionValue.PENDING
            manual = DecisionValue(row["manual_override"]) if row["manual_override"] else None
            labels = frozenset(json.loads(row["issue_tags_json"] or "[]"))
            for label in labels:
                issues[label] += 1
            record = DecisionRecord(
                run_id=run_id, asset_id=row["asset_id"], auto_decision=auto,
                manual_override=manual, issues=labels,
                reason_codes=tuple(json.loads(row["reasons_json"] or "[]")),
                origin=(DecisionOrigin.USER if manual is not None else
                        DecisionOrigin.AUTO if row["auto_decision"] else DecisionOrigin.UNDECIDED),
                revision=int(row["revision"] or 0),
                updated_at_utc=(datetime.fromisoformat(row["updated_at_utc"])
                                if row["updated_at_utc"] else datetime.now(timezone.utc)),
            )
            records.append(record)
            counts[record.effective_decision.value] += 1
        return DecisionSnapshot(
            run_id=run_id, revision=revision, decisions=tuple(records),
            keep_count=counts["KEEP"], reject_count=counts["REJECT"],
            pending_count=counts["PENDING"], issue_counts=dict(issues),
        )

    def list_runs(self) -> list[str]:
        return [
            row[0] for row in self.connection.execute(
                "SELECT run_id FROM runs ORDER BY created_at_utc,run_id"
            ).fetchall()
        ]

    def _import_legacy_mapping(
        self, run_id: str, mapping: dict[str, bool], source_hash: str
    ) -> tuple[int, int]:
        with self._write() as db:
            if db.execute(
                "SELECT 1 FROM legacy_imports WHERE run_id=? AND legacy_sha256=?",
                (run_id, source_hash),
            ).fetchone():
                return 0, len(mapping)
            revision = self._version(run_id)
            imported = skipped = 0
            for asset_id, keep in sorted(mapping.items()):
                if db.execute(
                    "SELECT 1 FROM run_assets WHERE run_id=? AND asset_id=?",
                    (run_id, asset_id),
                ).fetchone() is None:
                    skipped += 1
                    continue
                existing = db.execute(
                    "SELECT auto_decision,manual_override,issue_tags_json,reasons_json "
                    "FROM decisions WHERE run_id=? AND asset_id=?", (run_id, asset_id),
                ).fetchone()
                if existing is not None and existing["manual_override"] is not None:
                    skipped += 1
                    continue
                auto = (
                    DecisionValue(existing["auto_decision"])
                    if existing else DecisionValue.PENDING
                )
                record = DecisionRecord(
                    run_id=run_id, asset_id=asset_id, auto_decision=auto,
                    manual_override=DecisionValue.KEEP if keep else DecisionValue.REJECT,
                    issues=frozenset(json.loads(existing["issue_tags_json"] or "[]"))
                        if existing else frozenset(),
                    reason_codes=tuple(json.loads(existing["reasons_json"] or "[]"))
                        if existing else (),
                )
                revision += 1
                self._write_decision_locked(record, revision)
                imported += 1
            db.execute(
                "UPDATE runs SET revision=?, updated_at_utc=? WHERE run_id=?",
                (revision, _utc(), run_id),
            )
            db.execute(
                "INSERT INTO legacy_imports(run_id,legacy_sha256,imported_count,imported_at_utc)"
                " VALUES(?,?,?,?)",
                (run_id, source_hash, imported, _utc()),
            )
        return imported, skipped
