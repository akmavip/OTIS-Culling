"""CM02: SQLite revision-safe session data and legacy override migration."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path

import pytest


def _api():
    root = Path.cwd()
    assert (root / "src/otis_culling/storage/repository.py").is_file(), (
        "CM02 requires a SQLite ProjectRepository, not only legacy JSON"
    )
    from otis_culling.domain.contracts import (
        CullingRun, DecisionRecord, DecisionValue, SourceRoot, SourceRoots
    )
    from otis_culling.domain.settings import CullingSettings
    from otis_culling.storage.repository import ProjectRepository, StaleRevisionError
    from otis_culling.storage.legacy_overrides import migrate_legacy_overrides
    return CullingRun, DecisionRecord, DecisionValue, SourceRoot, SourceRoots, CullingSettings, ProjectRepository, StaleRevisionError, migrate_legacy_overrides


def _run(tmp_path: Path, *, extra_root=False):
    _, _, _, SourceRoot, SourceRoots, Settings, Repo, _, _ = _api()
    source = tmp_path / "photo-source"
    source.mkdir(exist_ok=True)
    (source / "DSC001.JPG").write_bytes(b"synthetic-source")
    root = SourceRoot(root_id="jpg-root", path=source, kind="JPG")
    raw = None
    if extra_root:
        raw_folder = tmp_path / "raw-source"
        raw_folder.mkdir(exist_ok=True)
        (raw_folder / "DSC001.JPG").write_bytes(b"different synthetic-root")
        raw = SourceRoot(root_id="raw-root", path=raw_folder, kind="RAW")
    repo = Repo.open(tmp_path / "app-cache" / "projects.db")
    run = repo.create_run(SourceRoots(jpg_root=root, raw_root=raw), Settings())
    repo.register_asset(
        run.run_id, asset_id="jpg-1", root_id=root.root_id,
        relative_path="DSC001.JPG", source_path=source / "DSC001.JPG",
    )
    return repo, run, source, raw


def test_sqlite_wal_source_sha_unchanged_on_decision_save_and_reopen(tmp_path):
    _, DecisionRecord, DecisionValue, _, _, _, Repo, _, _ = _api()
    repo, run, source, _ = _run(tmp_path)
    image = source / "DSC001.JPG"
    original_sha = hashlib.sha256(image.read_bytes()).hexdigest()
    assert repo.connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert repo.connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert repo.connection.execute("SELECT max(version) FROM schema_meta").fetchone()[0] == 1
    snapshot = repo.store_decision(
        DecisionRecord(
            run_id=run.run_id, asset_id="jpg-1", auto_decision=DecisionValue.REJECT,
            manual_override=DecisionValue.KEEP,
            issues=frozenset({"BLUR", "DUPLICATE"}),
            reason_codes=("face_blur",),
        ),
        expected_revision=0,
    )
    assert snapshot.revision == 1
    assert (snapshot.keep_count, snapshot.reject_count, snapshot.pending_count) == (1, 0, 0)
    assert snapshot.issue_counts == {"BLUR": 1, "DUPLICATE": 1}
    db_path = repo.db_path
    repo.close()
    repo = Repo.open(db_path)
    reopened = repo.get_snapshot(run.run_id)
    assert reopened.revision == 1
    assert reopened.decisions[0].manual_override == DecisionValue.KEEP
    repo.close()
    assert hashlib.sha256(image.read_bytes()).hexdigest() == original_sha


def test_stale_revision_rollback_and_unknown_asset_rejected(tmp_path):
    _, DecisionRecord, DecisionValue, _, _, _, _, StaleRevisionError, _ = _api()
    repo, run, _, _ = _run(tmp_path)
    try:
        decision = DecisionRecord(
            run_id=run.run_id, asset_id="jpg-1",
            auto_decision=DecisionValue.KEEP, manual_override=DecisionValue.REJECT,
            issues=frozenset({"EYES_CLOSED"}),
        )
        repo.store_decision(decision, expected_revision=0)
        with pytest.raises(StaleRevisionError):
            repo.store_decision(decision, expected_revision=0)
        assert repo.get_snapshot(run.run_id).revision == 1
        with pytest.raises(ValueError, match="ASSET_NOT_IN_RUN"):
            repo.store_decision(
                DecisionRecord(run_id=run.run_id, asset_id="missing",
                               auto_decision=DecisionValue.PENDING),
                expected_revision=1,
            )
        assert repo.get_snapshot(run.run_id).revision == 1
    finally:
        repo.close()


def test_duplicate_names_separate_roots_and_foreign_key_integrity(tmp_path):
    *_ignore, Repo, _, _ = _api()
    repo, run, source, raw_root = _run(tmp_path, extra_root=True)
    try:
        assert raw_root is not None
        raw_file = raw_root.path / "DSC001.JPG"
        repo.register_asset(
            run.run_id, asset_id="raw-1", root_id="raw-root",
            relative_path="DSC001.JPG", source_path=raw_file,
        )
        assert repo.asset_count(run.run_id) == 2
        assert len(repo.list_runs()) == 1
        with pytest.raises(ValueError, match="ROOT_NOT_IN_RUN"):
            repo.register_asset(run.run_id, "bad", "outside-root", "DSC001.JPG", raw_file)
    finally:
        repo.close()


def test_legacy_json_override_imports_idempotently_and_does_not_rewrite_input(tmp_path):
    _, _, DecisionValue, _, _, _, Repo, _, migrate = _api()
    repo, run, source, _ = _run(tmp_path)
    old_file = tmp_path / "previous_data" / "manual_overrides.json"
    old_file.parent.mkdir()
    old_file.write_text(json.dumps({"jpg-1": False, "unknown-asset": True}), encoding="utf-8")
    original_hash = hashlib.sha256(old_file.read_bytes()).hexdigest()
    result = migrate(old_file, repo=repo, run_id=run.run_id)
    assert result.imported == 1
    assert result.skipped == 1
    assert result.errors == ()
    repo.close()
    repo = Repo.open(tmp_path / "app-cache" / "projects.db")
    assert repo.get_snapshot(run.run_id).decisions[0].manual_override == DecisionValue.REJECT
    again = migrate(old_file, repo=repo, run_id=run.run_id)
    assert again.imported == 0
    repo.close()
    assert hashlib.sha256(old_file.read_bytes()).hexdigest() == original_hash


def test_corrupt_legacy_json_stays_untouched_and_generates_diagnostic(tmp_path):
    *_, migrate = _api()
    repo, run, _, _ = _run(tmp_path)
    legacy = tmp_path / "manual_overrides.json"
    legacy.write_bytes(b"{bad json")
    try:
        result = migrate(legacy, repo=repo, run_id=run.run_id)
        assert result.imported == 0
        assert "INVALID_JSON" in result.errors
        assert legacy.read_bytes() == b"{bad json"
        assert repo.get_snapshot(run.run_id).revision == 0
    finally:
        repo.close()


def test_schema_reopen_is_idempotent_and_missing_source_does_not_erase_history(tmp_path):
    _, DecisionRecord, DecisionValue, _, _, _, Repo, _, _ = _api()
    repo, run, source, _ = _run(tmp_path)
    repo.store_decision(DecisionRecord(
        run_id=run.run_id, asset_id="jpg-1",
        auto_decision=DecisionValue.REJECT, manual_override=DecisionValue.KEEP,
        issues=frozenset({"BLUR"})
    ), expected_revision=0)
    db_path = repo.db_path
    repo.close()
    # Simulate removable drive disappearing (rename test folder, do not delete data).
    source.rename(tmp_path / "disconnected_drive")
    reopened = Repo.open(db_path)
    try:
        assert reopened.get_snapshot(run.run_id).keep_count == 1
        assert reopened.connection.execute("SELECT count(*) FROM schema_meta").fetchone()[0] == 1
        assert reopened.asset_count(run.run_id) == 1
    finally:
        reopened.close()


def test_wal_allows_reader_to_see_committed_snapshot_across_connections(tmp_path):
    _, DecisionRecord, DecisionValue, _, _, _, Repo, _, _ = _api()
    writer, run, _, _ = _run(tmp_path)
    reader = Repo.open(writer.db_path)
    try:
        assert reader.get_snapshot(run.run_id).revision == 0
        writer.store_decision(DecisionRecord(
            run_id=run.run_id, asset_id="jpg-1",
            auto_decision=DecisionValue.REJECT, issues=frozenset({"BLUR"}),
        ), expected_revision=0)
        assert reader.get_snapshot(run.run_id).revision == 1
        assert reader.get_snapshot(run.run_id).reject_count == 1
    finally:
        reader.close()
        writer.close()
