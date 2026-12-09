"""CM13 persisted run metadata and lossless review snapshots (no photo bytes).

SQLite is private app data. All source file operations are read-only.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from .review_locks import applied_run_choices
from .transactions import atomic_write

import json
from pathlib import Path
import sqlite3
from typing import Sequence
from uuid import uuid4

from ..learning.preferences import PreferenceService
from ..core import CullingSettings, PhotoAsset, PhotoDecision, policy_disposition, review_outcome, update_face_check_issue
from ..domain.settings import serialize_settings, validate_settings
from ..engine import PhotoAnalysis
from ..sources.fingerprints import capture_source_fingerprints


@dataclass(frozen=True)
class SessionEntry:
    run_id: str
    source_root: Path | None
    raw_root: Path | None
    source_mode: str
    total: int
    kept: int
    rejected: int
    created_at_utc: str
    review_count: int = 0


def _counts(status, decision, quality, version):
    if (quality or {}).get("policy_result") and version in (None, 3):
        action, _ = policy_disposition(status, decision, quality)
        return int(action == "keep"), int(action == "reject"), int(action == "review")
    outcome = review_outcome(status, decision, quality, version)
    return int(outcome is True), int(outcome is False), int(status == "OK" and outcome is None)


def _review_settings(encoded):
    values = json.loads(encoded) if encoded is not None else {}
    version = values.get("workflow_version")
    if version is not None and (type(version) is not int or version not in (1, 2, 3)):
        raise ValueError("INVALID_WORKFLOW_VERSION")
    enabled = values.get("eye_sensitivity", 67) > 0 or values.get("blur_sensitivity", 67) > 0
    return version, enabled


def _snapshot_counts(photo, run_version, face_enabled):
    saved = photo["decision"]
    decision = PhotoDecision(photo["asset_id"], issues=set(saved.get("issues", ())),
                             auto_keep=saved["auto_keep"], override=saved.get("override"))
    version = photo.get("workflow_version")
    if version is not None and (type(version) is not int or version not in (1, 2, 3)):
        raise ValueError("INVALID_WORKFLOW_VERSION")
    if type(decision.auto_keep) is not bool or (decision.override is not None and type(decision.override) is not bool):
        raise ValueError("INVALID_SAVED_DECISION")
    version = version or run_version
    quality = photo.get("quality_evidence", {})
    update_face_check_issue(decision, photo.get("diagnostics", ()), quality, version, face_enabled,
                            photo.get("face_evidence", {}))
    return _counts(photo["status"], decision, quality, version)


class SessionCatalog:
    def __init__(self, path: Path):
        self.db_path=Path(path)
        self.db_path.parent.mkdir(parents=True,exist_ok=True)
        self.connection=sqlite3.connect(self.db_path,isolation_level=None,timeout=5.0)
        self.connection.row_factory=sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=5000")
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS session_catalog(
                run_id TEXT PRIMARY KEY,
                source_root TEXT,
                raw_root TEXT,
                source_mode TEXT NOT NULL,
                total INTEGER NOT NULL,
                kept INTEGER NOT NULL,
                rejected INTEGER NOT NULL,
                created_at_utc TEXT NOT NULL,
                settings_json TEXT,
                project_id TEXT,
                review_count INTEGER NOT NULL DEFAULT 0,
                review_dirty INTEGER NOT NULL DEFAULT 0
            )
        """)
        with atomic_write(self.connection):
            columns = self.connection.execute("PRAGMA table_info(session_catalog)")
            names = {column["name"] for column in columns}
            if "review_dirty" not in names:
                self.connection.execute(
                    "ALTER TABLE session_catalog ADD COLUMN review_dirty INTEGER NOT NULL DEFAULT 0"
                )
            if "review_count" not in names:
                self.connection.execute(
                    "ALTER TABLE session_catalog ADD COLUMN review_count INTEGER NOT NULL DEFAULT 0"
                )
            if "settings_json" not in names:
                self.connection.execute("ALTER TABLE session_catalog ADD COLUMN settings_json TEXT")
            if "project_id" not in names:
                self.connection.execute("ALTER TABLE session_catalog ADD COLUMN project_id TEXT")
            self.connection.execute("""CREATE INDEX IF NOT EXISTS idx_catalog_project_roots
                                     ON session_catalog(source_root,raw_root)""")
            self.connection.execute("""
                UPDATE session_catalog AS r SET project_id=(
                    SELECT min(s.run_id) FROM session_catalog s
                    WHERE s.source_root IS r.source_root AND s.raw_root IS r.raw_root)
                WHERE r.project_id IS NULL
            """)
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS run_photo_snapshots(
                run_id TEXT NOT NULL REFERENCES session_catalog(run_id) ON DELETE CASCADE,
                asset_id TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                PRIMARY KEY(run_id,asset_id)
            )
        """)
        self._migrate_review_counts()
        self.preferences = PreferenceService(self.connection)
        self._upgrade_duplicate_groups()

    def _upgrade_duplicate_groups(self):
        """Upgrade complete saved sets atomically, retaining original review history."""
        from collections import defaultdict
        from ..culling.scenes import KEY, resolve_set
        marker = "named_single_clean_duplicate_sets_v1"
        db = self.connection
        with atomic_write(db):
            if db.execute("SELECT 1 FROM ui_migrations WHERE name=?", (marker,)).fetchone():
                return
            runs = db.execute("""SELECT DISTINCT run_id FROM run_photo_snapshots
                WHERE CASE WHEN json_valid(payload_json)
                    THEN json_extract(payload_json, '$.quality_evidence.burst_v3.set_id') END IS NOT NULL""").fetchall()
            complete = True
            for run in runs:
                run_id = run[0]
                groups = defaultdict(list)
                try:
                    rows = self.load_run(run_id)
                except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
                    complete = False
                    continue
                for row in rows:
                    rel = row.quality_evidence.get(KEY, {})
                    if rel.get("set_id"):
                        groups[rel["set_id"]].append(row)
                updated = []
                for members in groups.values():
                    if all(r.quality_evidence[KEY].get("duplicate_count") == len(members) - 1
                           and "original_auto_keep" in r.quality_evidence[KEY] for r in members):
                        resolve_set(members)
                        updated.extend(members)
                self.update_decisions(run_id, updated, manual_review=True, manual_asset_ids=set())
            if complete:
                db.execute("INSERT INTO ui_migrations VALUES(?)", (marker,))

    def _migrate_review_counts(self):
        """Recount complete historical snapshots once without touching decisions or source files."""
        db = self.connection
        marker = "session_catalog_review_dispositions_v3"
        with atomic_write(db):
            db.execute("CREATE TABLE IF NOT EXISTS ui_migrations (name TEXT PRIMARY KEY)")
            # This recount includes unreadable rows. An older executable must not add them a second time.
            db.execute("INSERT OR IGNORE INTO ui_migrations VALUES('session_catalog_unreadable_counts_v1')")
            # The previous version can still write binary counts in the same catalog.
            # Track its touched runs in SQLite, including writes from another process.
            for event, owner in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS review_dirty_{event.lower()}_v3
                    AFTER {event} ON run_photo_snapshots
                    BEGIN UPDATE session_catalog SET review_dirty=1
                          WHERE run_id={owner}.run_id AND review_dirty=0; END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS review_dirty_workflow_v3
                AFTER UPDATE OF settings_json ON session_catalog
                WHEN OLD.settings_json IS NOT NEW.settings_json
                BEGIN UPDATE session_catalog SET review_dirty=1 WHERE run_id=NEW.run_id; END""")
            if not db.execute("SELECT 1 FROM ui_migrations WHERE name=?", (marker,)).fetchone():
                db.execute("UPDATE session_catalog SET review_dirty=1")
                db.execute("INSERT INTO ui_migrations(name) VALUES(?)", (marker,))
            self._refresh_review_counts()

    def _refresh_review_counts(self, run_id=None):
        db = self.connection
        query = """SELECT run_id, total, settings_json
                   FROM session_catalog WHERE review_dirty=1"""
        args = ()
        if run_id is not None:
            query += " AND run_id=?"
            args = (run_id,)
        with atomic_write(db):
            for run in db.execute(query, args).fetchall():
                snapshots = db.execute(
                    "SELECT payload_json FROM run_photo_snapshots WHERE run_id=?", (run["run_id"],)
                )
                kept = rejected = review = size = 0
                try:
                    version, face_enabled = _review_settings(run["settings_json"])
                    for row in snapshots:
                        k, r, q = _snapshot_counts(json.loads(row[0]), version, face_enabled)
                        kept += k
                        rejected += r
                        review += q
                        size += 1
                except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
                    # Preserve this run's last totals. Repairing its settings or snapshots
                    # will mark it dirty again; other runs remain usable.
                    size = -1
                if size == run["total"]:
                    db.execute("""UPDATE session_catalog SET kept=?, rejected=?, review_count=?, review_dirty=0
                                  WHERE run_id=?""", (kept, rejected, review, run["run_id"]))
                else:
                    # Earlier catalogs can contain summary-only entries.
                    db.execute("UPDATE session_catalog SET review_dirty=0 WHERE run_id=?", (run["run_id"],))

    def _run_review_settings(self, run_id):
        row = self.connection.execute(
            "SELECT settings_json FROM session_catalog WHERE run_id=?",
            (run_id,),
        ).fetchone()
        return _review_settings(row[0] if row is not None else None)

    @staticmethod
    def _physical(path: Path, jpg_root:Path|None, raw_root:Path|None)->dict:
        candidate=Path(path).resolve(strict=True)
        for role,root in (("JPG",jpg_root),("RAW",raw_root)):
            if root is not None and candidate.is_relative_to(root):
                stat=candidate.stat()
                return {
                    "role":role,
                    "relative":candidate.relative_to(root).as_posix(),
                    "size_bytes":stat.st_size,
                    "mtime_ns":stat.st_mtime_ns,
                }
        raise ValueError("PHYSICAL_MEMBER_OUTSIDE_SOURCE_ROOT")

    def _serialize_photo(self, record:PhotoAnalysis, jpg_root:Path|None,
                         raw_root:Path|None, workflow_version:int|None)->str:
        asset=record.asset
        primary=self._physical(asset.path,jpg_root,raw_root)
        companions=[
            self._physical(member,jpg_root,raw_root)
            for member in asset.companions
        ]
        for path, physical in zip((asset.path, *asset.companions),
                                  (primary, *companions)):
            fingerprint = record.source_fingerprints.get(str(path))
            if fingerprint is not None:
                physical["analysis_fingerprint"] = dict(fingerprint)
        dec=record.decision
        payload={
            "asset_id":asset.asset_id,
            "primary":primary,
            "companions":companions,
            "captured_at":asset.captured_at,
            "timestamp_confidence":asset.timestamp_confidence,
            "capture_clock":asset.capture_clock,
            "media_type":asset.media_type,
            "width":asset.width,
            "height":asset.height,
            "source_dimensions_known":asset.source_dimensions_known,
            "pair_conflict":asset.pair_conflict,
            "is_readable":asset.is_readable,
            "status":record.status,
            "workflow_version":record.workflow_version or workflow_version,
            "eye_status":record.eye_status,
            "face_count":record.face_count,
            "face_regions":record.face_regions,
            "face_evidence":record.face_evidence,
            "quality_evidence":record.quality_evidence,
            "diagnostics":record.diagnostics,
            "sharpness":record.sharpness,
            "phash_hex":record.phash.hex() if record.phash else None,
            "color_signature":record.color_signature,
            "decision":{
                "issues":sorted(dec.issues),
                "auto_keep":dec.auto_keep,
                "override":dec.override,
                "reason_codes":dec.reason_codes,
                "machine_rank":dec.machine_rank,
                "group_id":dec.group_id,
                "revision":dec.revision,
            }
        }
        return json.dumps(payload,ensure_ascii=False,sort_keys=True)

    @staticmethod
    def _encode_settings(settings: CullingSettings, source_mode: str) -> str:
        data = asdict(settings)
        data["source_mode"] = source_mode
        return json.dumps(serialize_settings(validate_settings(data)), ensure_ascii=False)

    def record_run(self,source_root:Path|None,raw_root:Path|None,
                   *,source_mode:str, records:Sequence[PhotoAnalysis],
                   settings:CullingSettings|None=None)->SessionEntry:
        if source_root is None and raw_root is None:
            raise ValueError("RUN_HAS_NO_SOURCE_ROOT")
        jpg=Path(source_root).resolve(strict=True) if source_root else None
        raw=Path(raw_root).resolve(strict=True) if raw_root else None
        version = settings.workflow_version if settings else None
        enabled = settings is None or settings.eye_sensitivity > 0 or settings.blur_sensitivity > 0
        kept = rejected = review = 0
        for item in records:
            decision = replace(item.decision, issues=set(item.decision.issues))
            update_face_check_issue(decision, item.diagnostics, item.quality_evidence,
                                    item.workflow_version or version, enabled, item.face_evidence)
            k, r, q = _counts(item.status, decision, item.quality_evidence, item.workflow_version or version)
            kept += k
            rejected += r
            review += q
        run_id=str(uuid4())
        created=datetime.now(timezone.utc).isoformat()
        snapshot=[
            (run_id,item.asset.asset_id,self._serialize_photo(item,jpg,raw,version))
            for item in records
        ]
        entry=SessionEntry(
            run_id, jpg, raw, str(source_mode),len(records),
            kept,rejected,created,review
        )
        settings_json = self._encode_settings(settings, source_mode) if settings is not None else None
        db=self.connection
        db.execute("BEGIN IMMEDIATE")
        try:
            roots = (str(jpg) if jpg else None, str(raw) if raw else None)
            prior = db.execute("""SELECT project_id FROM session_catalog
                                WHERE source_root IS ? AND raw_root IS ?
                                ORDER BY created_at_utc DESC,run_id DESC LIMIT 1""", roots).fetchone()
            project_id = prior[0] if prior else run_id
            db.execute(
                "INSERT INTO session_catalog "
                "(run_id,source_root,raw_root,source_mode,total,kept,rejected,created_at_utc,settings_json,project_id,review_count) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id,str(jpg) if jpg else None,str(raw) if raw else None,
                    entry.source_mode,entry.total,entry.kept,entry.rejected,created,settings_json,project_id,entry.review_count
                )
            )
            db.executemany(
                "INSERT INTO run_photo_snapshots(run_id,asset_id,payload_json) "
                "VALUES(?,?,?)",snapshot
            )
            db.execute("UPDATE session_catalog SET review_dirty=0 WHERE run_id=?", (run_id,))
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        return entry

    def update_run_settings(self, run_id: str, settings: CullingSettings):
        db = self.connection
        with atomic_write(db):
            row = db.execute(
                "SELECT source_mode FROM session_catalog WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise ValueError("RUN_NOT_FOUND")
            db.execute(
                "UPDATE session_catalog SET settings_json=? WHERE run_id=?",
                (self._encode_settings(settings, row["source_mode"]), run_id),
            )

    def load_run_snapshot(self, run_id: str) -> tuple[
        SessionEntry, tuple[PhotoAnalysis, ...], CullingSettings | None
    ]:
        db = self.connection
        with atomic_write(db):
            entry = self._entry(run_id)
            row = db.execute(
                "SELECT settings_json FROM session_catalog WHERE run_id=?", (run_id,)
            ).fetchone()
            settings = None
            if row["settings_json"] is not None:
                validated = validate_settings(json.loads(row["settings_json"]))
                settings = CullingSettings(**{
                    name: getattr(validated, name)
                    for name in CullingSettings.__dataclass_fields__
                })
            return entry, self.load_run(run_id), settings

    def update_decision(self,run_id:str,record:PhotoAnalysis)->bool:
        """Persist a review event into an existing snapshot, without reading photos."""
        try:
            return bool(self.update_decisions(run_id, [record]))
        except ValueError as exc:
            if exc.args == ("SNAPSHOT_ASSET_NOT_IN_RUN",):
                return False
            raise

    def update_decisions(
        self, run_id: str, records: Sequence[PhotoAnalysis], *,
        expected_revisions: dict[str, int] | None = None,
        manual_review: bool = False,
        manual_asset_ids: set[str] | None = None,
        persist_analysis: bool = False,
        persist_retouch: bool = False,
        persist_table_toast: bool = False,
    ) -> int:
        """Persist a batch of decisions and opt in to updating validated analysis."""
        if manual_review and persist_analysis:
            raise ValueError("MANUAL_REVIEW_CANNOT_UPDATE_ANALYSIS")
        if not records:
            return 0
        if persist_table_toast and (expected_revisions is None or manual_review or persist_analysis
                                    or persist_retouch or self._entry(run_id).source_mode != "RAW_ONLY"):
            raise ValueError("TABLE_TOAST_INVALID_UPDATE")
        db = self.connection
        kept_delta = 0
        rejected_delta = 0
        review_delta = 0
        manual_changes = []
        with atomic_write(db):
            self._refresh_review_counts(run_id)
            run_version, face_enabled = self._run_review_settings(run_id)
            for record in records:
                row=db.execute(
                    "SELECT payload_json FROM run_photo_snapshots "
                    "WHERE run_id=? AND asset_id=?",
                    (run_id,record.asset.asset_id)
                ).fetchone()
                if row is None:
                    raise ValueError("SNAPSHOT_ASSET_NOT_IN_RUN")
                obj=json.loads(row["payload_json"])
                before_info=obj["decision"]
                if (expected_revisions is not None and
                        before_info["revision"] != expected_revisions[record.asset.asset_id]):
                    raise ValueError("Quyết định đã thay đổi. Hãy mở lại phiên để làm mới.")
                old_kept, old_rejected, old_review = _snapshot_counts(obj, run_version, face_enabled)
                if persist_analysis:
                    # Primary and companion fingerprints still attest the
                    # source at the original analysis, even after invalidation.
                    obj.update({
                        "status": record.status,
                        "workflow_version": record.workflow_version or run_version,
                        "eye_status": record.eye_status,
                        "diagnostics": list(record.diagnostics),
                        "face_count": record.face_count,
                        "face_regions": record.face_regions,
                        "face_evidence": record.face_evidence,
                        "quality_evidence": record.quality_evidence,
                        "phash_hex": record.phash.hex() if record.phash else None,
                        "sharpness": record.sharpness,
                        "color_signature": record.color_signature,
                    })
                    # V9_AB_PATCH: refilter may recover missing clock metadata
                    # after source fingerprint validation. Do not replace a
                    # saved clock or promote stale evidence.
                    from ..sources.capture_timeline import clock_for
                    if (obj.get("capture_clock") is None and
                            record.quality_evidence.get("capture_clock_recovered_v9") is True and
                            not record.quality_evidence.get("source_requires_reanalysis") and
                            "METRICS_CACHE_STALE_REANALYZE" not in record.diagnostics and
                            clock_for(record.asset) is not None):
                        obj["capture_clock"] = record.asset.capture_clock
                if manual_review and "burst_v3" in record.quality_evidence:
                    # A review can change a whole confirmed set's representative.
                    obj.setdefault("quality_evidence", {})["burst_v3"] = record.quality_evidence["burst_v3"]
                if manual_review:
                    quality = obj.setdefault("quality_evidence", {})
                    for key in ("delivery_v9","delivery_summary_v9"):
                        if key in record.quality_evidence:
                            quality[key] = record.quality_evidence[key]
                        else:
                            quality.pop(key, None)
                if persist_table_toast:
                    from ..culling.table_toast import TABLE_TOAST, enabled_for_profile, table_toast_marker, toast_lead_state

                    quality = obj.get("quality_evidence", {})
                    profile = quality.get("policy_result", {}).get("profile", {})
                    if TABLE_TOAST in quality or not enabled_for_profile(profile):
                        raise ValueError("TABLE_TOAST_ALREADY_CONFIRMED_OR_UNSUPPORTED")
                    if record.decision.revision != before_info["revision"] + 1:
                        raise ValueError("TABLE_TOAST_INVALID_UPDATE")
                    marker = record.quality_evidence.get(TABLE_TOAST, {})
                    quality[TABLE_TOAST] = table_toast_marker(toast_lead_state(record.quality_evidence),
                                                              reject_clear_defect=marker.get("reject_clear_defect", False))
                if persist_retouch:
                    # Only these plan fields can change as a consequence of a manual
                    # reject or its undo. Keep the saved source measurements intact.
                    from ..culling.merge_review import KEYS
                    quality = obj.setdefault("quality_evidence", {})
                    for key in KEYS:
                        if key in record.quality_evidence:
                            quality[key] = record.quality_evidence[key]
                        else:
                            quality.pop(key, None)
                result = obj.get("quality_evidence", {}).get("policy_result")
                if result:
                    if manual_review and record.quality_evidence.get("policy_result"):
                        result = obj["quality_evidence"]["policy_result"] = dict(record.quality_evidence["policy_result"])
                    action, reason = policy_disposition(record.status, record.decision, obj["quality_evidence"])
                    result.update(final_action=action, final_reason=reason)
                dec=record.decision
                obj["decision"]={
                    "issues":sorted(dec.issues),
                    "auto_keep":dec.auto_keep,
                    "override":dec.override,
                    "reason_codes":list(dec.reason_codes),
                    "machine_rank":dec.machine_rank,
                    "group_id":dec.group_id,
                    "revision":dec.revision,
                }
                db.execute(
                    "UPDATE run_photo_snapshots SET payload_json=? "
                    "WHERE run_id=? AND asset_id=?",
                    (json.dumps(obj,ensure_ascii=False,sort_keys=True),
                     run_id,record.asset.asset_id)
                )
                if (manual_review and expected_revisions is not None and dec.revision == before_info["revision"] + 1
                        and (manual_asset_ids is None or record.asset.asset_id in manual_asset_ids)):
                    manual_changes.append(obj)
                kept, rejected, review = _snapshot_counts(obj, run_version, face_enabled)
                kept_delta += kept - old_kept
                rejected_delta += rejected - old_rejected
                review_delta += review - old_review
            db.execute(
                "UPDATE session_catalog SET kept=kept+?, rejected=rejected+?, review_count=review_count+?, review_dirty=0 "
                "WHERE run_id=?",
                (kept_delta, rejected_delta, review_delta, run_id),
            )
            if manual_changes:
                self.preferences._observe_manual_batch(run_id, manual_changes)
            return len(records)

    def list_runs(self)->tuple[SessionEntry,...]:
        query = "SELECT * FROM session_catalog ORDER BY created_at_utc DESC,run_id DESC"
        rows = self.connection.execute(query).fetchall()
        if any(row["review_dirty"] for row in rows):
            with atomic_write(self.connection):
                self._refresh_review_counts()
                rows = self.connection.execute(query).fetchall()
        return tuple(SessionEntry(
            run_id=row["run_id"],
            source_root=Path(row["source_root"]) if row["source_root"] else None,
            raw_root=Path(row["raw_root"]) if row["raw_root"] else None,
            source_mode=row["source_mode"],total=int(row["total"]),
            kept=int(row["kept"]),rejected=int(row["rejected"]),
            created_at_utc=row["created_at_utc"],review_count=int(row["review_count"])
        ) for row in rows)

    def _entry(self,run_id:str)->SessionEntry:
        entry=next((item for item in self.list_runs()
                    if item.run_id==run_id),None)
        if entry is None:
            raise ValueError("RUN_NOT_FOUND")
        return entry

    @staticmethod
    def load_run_snapshot_readonly(db_path: Path, run_id: str, *, should_cancel=None):
        """Read one consistent WAL snapshot on a worker, without migrations or writes."""
        from ..sources.fingerprints import FingerprintCancelled
        uri = Path(db_path).resolve(strict=True).as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5.0)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA query_only=ON")
            if should_cancel is not None:
                db.set_progress_handler(lambda: int(should_cancel()), 1000)
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM session_catalog WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise ValueError("RUN_NOT_FOUND")
            entry = SessionEntry(
                run_id=row["run_id"],
                source_root=Path(row["source_root"]) if row["source_root"] else None,
                raw_root=Path(row["raw_root"]) if row["raw_root"] else None,
                source_mode=row["source_mode"], total=int(row["total"]),
                kept=int(row["kept"]), rejected=int(row["rejected"]),
                created_at_utc=row["created_at_utc"], review_count=int(row["review_count"]),
            )
            encoded = row["settings_json"]
            settings = None
            if encoded is not None:
                validated = validate_settings(json.loads(encoded))
                settings = CullingSettings(**{
                    name: getattr(validated, name)
                    for name in CullingSettings.__dataclass_fields__
                })
            version, face_enabled = _review_settings(encoded)
            records = SessionCatalog._restore_run_rows(
                db, entry, version, face_enabled, should_cancel=should_cancel)
            if records and len(records) != entry.total:
                raise ValueError("SESSION_SNAPSHOT_INCOMPLETE")
            if row["review_dirty"] and len(records) == entry.total:
                counts = [_counts(r.status, r.decision, r.quality_evidence, r.workflow_version)
                          for r in records]
                entry = replace(entry, kept=sum(c[0] for c in counts),
                                rejected=sum(c[1] for c in counts),
                                review_count=sum(c[2] for c in counts))
            if should_cancel is not None and should_cancel():
                raise FingerprintCancelled()
            db.execute("COMMIT")
            return entry, records, settings
        except sqlite3.OperationalError:
            if should_cancel is not None and should_cancel():
                raise FingerprintCancelled() from None
            raise
        finally:
            db.close()

    def load_run(self,run_id:str)->tuple[PhotoAnalysis,...]:
        entry=self._entry(run_id)
        run_version, face_enabled = self._run_review_settings(run_id)
        return self._restore_run_rows(self.connection, entry, run_version, face_enabled)

    @staticmethod
    def _restore_run_rows(db, entry, run_version, face_enabled, *, should_cancel=None):
        from ..sources.fingerprints import FingerprintCancelled
        roots={"JPG":entry.source_root,"RAW":entry.raw_root}
        rows=db.execute(
            "SELECT payload_json FROM run_photo_snapshots "
            "WHERE run_id=? ORDER BY asset_id",(entry.run_id,)
        )
        choices = applied_run_choices(db, entry.run_id)
        restored=[]
        for row in rows:
            if should_cancel is not None and should_cancel():
                raise FingerprintCancelled()
            obj=json.loads(row["payload_json"])
            primary=obj["primary"]
            root=roots.get(primary["role"])
            if root is None:
                raise ValueError("SESSION_SOURCE_ROOT_MISSING")
            source=root/primary["relative"]
            companions=tuple(
                roots[item["role"]]/item["relative"]
                for item in obj["companions"]
            )
            asset=PhotoAsset(
                asset_id=obj["asset_id"],path=source,root=root,
                relative_path=primary["relative"],
                width=int(obj["width"]),height=int(obj["height"]),
                source_dimensions_known=obj.get("source_dimensions_known") is True,
                captured_at=float(obj["captured_at"]),
                timestamp_confidence=obj.get("timestamp_confidence", "UNKNOWN"),
                capture_clock=obj.get("capture_clock"),
                is_readable=bool(obj["is_readable"]),
                pair_conflict=obj.get("pair_conflict") is True,
                media_type=obj["media_type"],companions=companions
            )
            dec=obj["decision"]
            decision=PhotoDecision(
                asset_id=obj["asset_id"],issues=set(dec["issues"]),
                auto_keep=bool(dec["auto_keep"]),override=dec["override"],
                reason_codes=list(dec["reason_codes"]),
                machine_rank=dec["machine_rank"],group_id=dec["group_id"],
                revision=int(dec["revision"]),
                restored_override=dec["override"] is not None and choices.get(obj["asset_id"]) is not dec["override"],
            )
            update_face_check_issue(decision, obj.get('diagnostics', ()), obj.get('quality_evidence', {}),
                                    obj.get('workflow_version') or run_version, face_enabled, obj.get('face_evidence', {}))
            restored.append(PhotoAnalysis(
                asset=asset,decision=decision,status=obj["status"],
                workflow_version=obj.get("workflow_version") or run_version,
                eye_status=obj["eye_status"],
                face_count=int(obj["face_count"]),
                face_regions=[tuple(x) for x in obj["face_regions"]],
                face_evidence=dict(obj.get("face_evidence", {})),
                quality_evidence=dict(obj.get("quality_evidence", {})),
                diagnostics=list(obj["diagnostics"]),
                sharpness=obj["sharpness"],
                phash=bytes.fromhex(obj["phash_hex"]) if obj["phash_hex"] else None,
                color_signature=tuple(obj["color_signature"])
                    if obj["color_signature"] else None,
                thumbnail_png=b"",
                source_fingerprints={
                    str(roots[member["role"]] / member["relative"]):
                        dict(member["analysis_fingerprint"])
                    for member in (primary, *obj["companions"])
                    if isinstance(member.get("analysis_fingerprint"), dict)
                },
            ))
        from ..culling.scenes import refresh_display_names
        refresh_display_names(restored)
        return tuple(restored)

    def relink(self,run_id:str,*,jpg_root:Path|None=None,
               raw_root:Path|None=None)->SessionEntry:
        entry=self._entry(run_id)
        proposed={
            "JPG":Path(jpg_root) if jpg_root is not None else entry.source_root,
            "RAW":Path(raw_root) if raw_root is not None else entry.raw_root,
        }
        for role,new_root in proposed.items():
            if new_root is None:
                continue
            if not new_root.is_dir() or new_root.is_symlink() or (
                hasattr(new_root,"is_junction") and new_root.is_junction()
            ):
                raise ValueError("RELINK_INVALID_ROOT:"+role)
            proposed[role] = new_root.resolve(strict=True)
        rows=self.connection.execute(
            "SELECT payload_json FROM run_photo_snapshots WHERE run_id=?",
            (run_id,)
        ).fetchall()
        for row in rows:
            obj=json.loads(row["payload_json"])
            for member in (obj["primary"],*obj["companions"]):
                root=proposed[member["role"]]
                if root is None:
                    raise ValueError("RELINK_MISSING_ROOT")
                relative = member["relative"]
                path = root / relative
                if not path.is_file() or path.is_symlink():
                    raise ValueError("RELINK_MEMBER_MISSING:" + relative)
                if not path.resolve(strict=True).is_relative_to(root):
                    raise ValueError("RELINK_MEMBER_OUTSIDE_ROOT:" + relative)
                fingerprint = member.get("analysis_fingerprint")
                expected = fingerprint if isinstance(fingerprint, dict) else member
                info = path.stat()
                if info.st_size != expected["size_bytes"] or info.st_mtime_ns != expected["mtime_ns"]:
                    raise ValueError("RELINK_FINGERPRINT_CONFLICT:" + relative)
                if isinstance(fingerprint, dict):
                    try:
                        actual = capture_source_fingerprints([path])[str(path)]
                    except OSError as exc:
                        raise ValueError("RELINK_FINGERPRINT_CONFLICT:" + relative) from exc
                    if actual != fingerprint:
                        raise ValueError("RELINK_FINGERPRINT_CONFLICT:" + relative)
        self.connection.execute(
            "UPDATE session_catalog SET source_root=?,raw_root=? WHERE run_id=?",
            (
                str(proposed["JPG"]) if proposed["JPG"] is not None else None,
                str(proposed["RAW"]) if proposed["RAW"] is not None else None,
                run_id
            )
        )
        return self._entry(run_id)

    def forget(self,run_id:str)->bool:
        with atomic_write(self.connection):
            row = self.connection.execute("SELECT project_id FROM session_catalog WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                return False
            self.connection.execute("DELETE FROM session_catalog WHERE run_id=?", (run_id,))
            self.preferences._refresh_project(row[0])
            return True

    def close(self):
        self.connection.close()
