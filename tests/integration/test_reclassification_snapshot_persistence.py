"""Persist evidence invalidation without altering source fingerprints or review history."""
from copy import deepcopy

import pytest

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.storage.session_catalog import SessionCatalog
from otis_culling.storage.transactions import atomic_write
from otis_culling.workflows.reclassify import CachedReclassifier, EvidenceContext


def sample_record(source, name, *, companions=()):
    path = source / f"{name}.jpg"
    path.write_bytes(name.encode())
    asset = PhotoAsset(name, path, source, path.name, companions=companions)
    return PhotoAnalysis(
        asset=asset,
        decision=PhotoDecision(name, {"EYES_CLOSED"}, True, None),
        status="OK",
        eye_status="CLOSED",
        face_regions=[(.1, .1, .3, .3)],
        face_count=1,
        face_evidence={"model_sha256": "old-model", "eye_regions": [{"x": .1}]},
        quality_evidence={"exposure": {"low_luma_fraction": .8}},
        phash=b"old-hash",
        sharpness=100.0,
        color_signature=(1.0, 2.0),
        diagnostics=["ORIGINAL_VALID_MEASUREMENT"],
        source_fingerprints=capture_source_fingerprints((path, *companions)),
    )


def invalidate(record):
    [changed] = CachedReclassifier().reclassify(
        [record], CullingSettings(duplicate_sensitivity=0),
        contexts={record.asset.asset_id: EvidenceContext(source_valid=False)},
    )
    changed.decision.revision = record.decision.revision + 1
    return changed


def test_reopening_does_not_resurrect_invalid_measurements_and_keeps_family_hashes(tmp_path):
    source = tmp_path / "jpg"
    raw = tmp_path / "raw"
    source.mkdir()
    raw.mkdir()
    companion = raw / "photo.xmp"
    companion.write_bytes(b"metadata")
    record = sample_record(source, "photo", companions=(companion,))
    record.decision.set_manual(False)
    prior_hashes = deepcopy(record.source_fingerprints)
    db_path = tmp_path / "private" / "sessions.db"

    catalog = SessionCatalog(db_path)
    entry = catalog.record_run(source, raw, source_mode="JPG_PLUS_RAW", records=[record])
    invalidated = invalidate(record)
    invalidated.source_fingerprints[str(companion)]["sha256"] = "forged-replacement"
    catalog.update_decisions(
        entry.run_id, [invalidated], expected_revisions={"photo": 1}, persist_analysis=True,
    )
    catalog.close()

    reopened = SessionCatalog(db_path)
    [saved] = reopened.load_run(entry.run_id)
    try:
        assert saved.face_evidence == {} and saved.face_regions == [] and saved.face_count == 0
        assert saved.quality_evidence == {} and saved.phash is None
        assert saved.sharpness is None and saved.color_signature is None
        assert saved.eye_status == "UNKNOWN"
        assert "METRICS_CACHE_STALE_REANALYZE" in saved.diagnostics
        assert saved.source_fingerprints == prior_hashes
        assert saved.decision.override is False and saved.decision.revision == 2
        assert capture_source_fingerprints((record.asset.path, companion)) == prior_hashes
    finally:
        reopened.close()


def test_manual_review_does_not_restore_measurements_from_an_older_object(tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    record = sample_record(source, "photo")
    catalog = SessionCatalog(tmp_path / "store" / "sessions.db")
    try:
        entry = catalog.record_run(source, None, source_mode="JPG_PLUS_RAW", records=[record])
        invalidated = invalidate(record)
        catalog.update_decisions(
            entry.run_id, [invalidated], expected_revisions={"photo": 0}, persist_analysis=True,
        )
        # Keep the stale measurements deliberately while supplying a new manual decision.
        record.decision.revision = 1
        record.decision.set_manual(False)
        catalog.update_decisions(
            entry.run_id, [record], expected_revisions={"photo": 1}, manual_review=True,
        )
        [saved] = catalog.load_run(entry.run_id)
        assert saved.face_regions == [] and saved.face_evidence == {}
        assert saved.quality_evidence == {} and saved.phash is None
        assert saved.eye_status == "UNKNOWN"
        assert "METRICS_CACHE_STALE_REANALYZE" in saved.diagnostics
        assert saved.decision.override is False and saved.decision.revision == 2
    finally:
        catalog.close()


def test_revision_conflict_rolls_back_earlier_evidence_and_run_settings(tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    records = [sample_record(source, name) for name in ("a", "b")]
    catalog = SessionCatalog(tmp_path / "store" / "sessions.db")
    baseline = CullingSettings(blur_sensitivity=67)
    try:
        entry = catalog.record_run(source, None, source_mode="JPG_PLUS_RAW", records=records, settings=baseline)
        with pytest.raises(ValueError, match="đã thay đổi"):
            with atomic_write(catalog.connection):
                catalog.update_run_settings(entry.run_id, CullingSettings(blur_sensitivity=11))
                catalog.update_decisions(
                    entry.run_id,
                    [invalidate(record) for record in records],
                    expected_revisions={"a": 0, "b": 99},
                    persist_analysis=True,
                )
        saved = catalog.load_run(entry.run_id)
        assert [row.face_evidence for row in saved] == [record.face_evidence for record in records]
        assert [row.decision.revision for row in saved] == [0, 0]
        setting_json, = catalog.connection.execute(
            "SELECT settings_json FROM session_catalog WHERE run_id=?", (entry.run_id,)
        ).fetchone()
        import json
        assert json.loads(setting_json)["blur_sensitivity"] == 67
        assert catalog.list_runs() == (entry,)
    finally:
        catalog.close()


def test_persisting_status_changes_updates_kept_and_rejected_counts(tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    record = sample_record(source, "photo")
    catalog = SessionCatalog(tmp_path / "store" / "sessions.db")
    try:
        entry = catalog.record_run(source, None, source_mode="JPG_PLUS_RAW", records=[record])
        record.status = "UNREADABLE"
        record.decision.revision = 1
        catalog.update_decisions(
            entry.run_id, [record], expected_revisions={"photo": 0}, persist_analysis=True,
        )
        [failed] = catalog.list_runs()
        assert (failed.kept, failed.rejected) == (0, 1)
        record.status = "UNSUPPORTED"
        record.decision.revision = 2
        catalog.update_decisions(
            entry.run_id, [record], expected_revisions={"photo": 1}, persist_analysis=True,
        )
        [unsupported] = catalog.list_runs()
        assert (unsupported.kept, unsupported.rejected) == (0, 0)
        assert catalog.load_run(entry.run_id)[0].status == "UNSUPPORTED"
    finally:
        catalog.close()
