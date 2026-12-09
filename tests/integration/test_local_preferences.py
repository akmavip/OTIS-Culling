"""Preference contributions use audited local manual events and share their transaction."""
from dataclasses import replace
import sqlite3

import pytest

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.desktop.review_controller import ReviewHistory
from otis_culling.engine import PhotoAnalysis
from otis_culling.storage.session_catalog import SessionCatalog
from otis_culling.storage.transactions import atomic_write


def run(catalog, folder, *, enabled=True, asset_id="one"):
    folder.mkdir(exist_ok=True)
    path = folder / "one.jpg"
    if not path.exists():
        path.write_bytes(b"synthetic fixture only")
    asset = PhotoAsset(asset_id, path, folder, path.name)
    record = PhotoAnalysis(asset, PhotoDecision(asset_id, issues={"DARK_IMAGE"}, auto_keep=False))
    return catalog.record_run(folder, None, source_mode="JPG_PLUS_RAW", records=[record],
                              settings=CullingSettings(learn_preferences=enabled)).run_id


def edit(catalog, run_id, value, *, action="review"):
    history = ReviewHistory(catalog.db_path, connection=catalog.connection)
    record, = catalog.load_run(run_id)
    key = record.asset.asset_id
    old = record.decision.revision
    with atomic_write(catalog.connection):
        if action == "review":
            history.record_many([(key, record.decision.override, value)], run_id=run_id)
        else:
            (asset, value) = getattr(history, action)(run_id=run_id)
            assert asset == key
        record.decision = replace(record.decision, revision=old + 1, override=value)
        catalog.update_decisions(run_id, [record], expected_revisions={key: old}, manual_review=True)


def test_only_manual_decisions_count_and_can_reset(tmp_path):
    path = tmp_path / "db"
    catalog = SessionCatalog(path)
    r = run(catalog, tmp_path / "photos")
    p = catalog.preferences
    assert p.update_from_verified_manual_decisions(r) is None
    edit(catalog, r, True)
    profile = p.get_for_run(r)
    assert (profile.reviewed_count, profile.kept, profile.rejected) == (1, 1, 0)
    assert profile.issue_counts == {"DARK_IMAGE": {"kept": 1, "rejected": 0}}
    assert p.update_from_verified_manual_decisions(r) == profile
    catalog.close()
    catalog = SessionCatalog(path)
    assert catalog.preferences.get_for_run(r) == profile
    edit(catalog, r, False)
    assert catalog.preferences.get_for_run(r).rejected == 1
    edit(catalog, r, None, action="undo")
    assert catalog.preferences.get_for_run(r).kept == 1
    edit(catalog, r, None, action="redo")
    assert catalog.preferences.get_for_run(r).rejected == 1
    catalog.preferences.reset_for_run(r)
    assert catalog.preferences.update_from_verified_manual_decisions(r) is None
    assert catalog.load_run(r)[0].decision.override is False
    assert ReviewHistory(path, connection=catalog.connection).can_undo(run_id=r)
    catalog.close()


def test_disabled_unapproved_stale_or_rolled_back_review_adds_no_contribution(tmp_path):
    catalog = SessionCatalog(tmp_path / "db")
    r = run(catalog, tmp_path / "photos", enabled=False)
    edit(catalog, r, True)
    assert catalog.preferences.get_for_run(r) is None
    catalog.update_run_settings(r, CullingSettings(learn_preferences=True))
    assert catalog.preferences.update_from_verified_manual_decisions(r) is None
    with pytest.raises(RuntimeError, match="rollback"):
        with atomic_write(catalog.connection):
            edit(catalog, r, False)
            raise RuntimeError("rollback")
    assert catalog.preferences.get_for_run(r) is None
    assert catalog.load_run(r)[0].decision.override is True
    other = run(catalog, tmp_path / "other")
    rec, = catalog.load_run(other)
    rec.decision.set_manual(True)
    catalog.update_decisions(other, [rec], expected_revisions={"one": 0}, manual_review=True)
    assert catalog.preferences.get_for_run(other) is None
    with pytest.raises(ValueError):
        catalog.update_decisions(other, [rec], expected_revisions={"one": 0}, manual_review=True)
    catalog.close()


def test_project_relink_deduplicates_repeated_asset_and_projects_reset_independently(tmp_path):
    catalog = SessionCatalog(tmp_path / "db")
    old, new = tmp_path / "old", tmp_path / "new"
    r1 = run(catalog, old)
    r2 = run(catalog, tmp_path / "other")
    edit(catalog, r1, True)
    edit(catalog, r2, False)
    first = catalog.preferences.get_for_run(r1)
    second = catalog.preferences.get_for_run(r2)
    assert first.project_id != second.project_id
    old.rename(new)
    catalog.relink(r1, jpg_root=new)
    r3 = run(catalog, new, asset_id="rescanned-at-new-path")
    edit(catalog, r3, False)
    profile = catalog.preferences.get_for_run(r1)
    assert profile.project_id == first.project_id == catalog.preferences.get_for_run(r3).project_id
    assert (profile.reviewed_count, profile.kept, profile.rejected) == (1, 0, 1)
    catalog.preferences.reset_for_run(r1)
    assert catalog.preferences.get_for_run(r3) is None
    assert catalog.preferences.get_for_run(r2) == second
    catalog.close()


def test_legacy_catalog_migration_preserves_review_and_does_not_infer_consent(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE session_catalog(run_id TEXT PRIMARY KEY, source_root TEXT, raw_root TEXT,"
                   "source_mode TEXT NOT NULL,total INTEGER NOT NULL,kept INTEGER NOT NULL,"
                   "rejected INTEGER NOT NULL,created_at_utc TEXT NOT NULL)")
        for r in ("old1", "old2"):
            db.execute("INSERT INTO session_catalog VALUES (?,?,NULL,'JPG_PLUS_RAW',0,0,0,'old')",
                       (r, str(tmp_path)))
    catalog = SessionCatalog(path)
    assert len(catalog.list_runs()) == 2
    assert catalog.preferences.project_for_run("old1") == catalog.preferences.project_for_run("old2")
    assert catalog.preferences.update_from_verified_manual_decisions("old1") is None
    catalog.close()


def test_stale_concurrent_review_and_forgotten_run_do_not_retain_votes(tmp_path):
    path = tmp_path / "db"
    owner, stale = SessionCatalog(path), SessionCatalog(path)
    r = run(owner, tmp_path / "photos")
    old, = stale.load_run(r)
    edit(owner, r, True)
    with pytest.raises(ValueError):
        with atomic_write(stale.connection):
            history = ReviewHistory(path, connection=stale.connection)
            history.record_many([("one", None, False)], run_id=r)
            old.decision.set_manual(False)
            stale.update_decisions(r, [old], expected_revisions={"one": 0}, manual_review=True)
    remembered = stale.preferences.get_for_run(r)
    assert remembered.kept == 1 and remembered.reviewed_count == 1
    assert stale.connection.execute("SELECT count(*) FROM ui_review_history").fetchone()[0] == 1
    assert owner.forget(r)
    assert stale.preferences.get(remembered.project_id) is None
    owner.close()
    stale.close()


def test_preference_storage_keeps_only_known_issue_tags(tmp_path):
    catalog = SessionCatalog(tmp_path / "db")
    r = run(catalog, tmp_path / "photos")
    rec, = catalog.load_run(r)
    rec.decision.issues.add("private free-form diagnostic")
    rec.decision.revision = 1
    catalog.update_decisions(r, [rec], expected_revisions={"one": 0})
    edit(catalog, r, True)
    assert set(catalog.preferences.get_for_run(r).issue_counts) == {"DARK_IMAGE"}
    persisted = catalog.connection.execute("SELECT issues_json FROM local_preference_votes").fetchone()[0]
    assert "private" not in persisted
    catalog.close()


def test_five_disabled_sessions_preserve_manual_review_without_learning_or_network(tmp_path, monkeypatch):
    """T-C28: opt-out stays effective across five local sessions and restart."""
    import socket
    import subprocess
    from hashlib import sha256

    def forbidden(*args, **kwargs):
        raise AssertionError("Disabled local preferences must not start network or training work")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    path = tmp_path / "five-sessions.db"
    source = tmp_path / "photos"
    catalog = SessionCatalog(path)
    run_ids = []
    try:
        for _ in range(5):
            run_id = run(catalog, source, enabled=False)
            run_ids.append(run_id)
            edit(catalog, run_id, True)
            edit(catalog, run_id, False)
            assert catalog.preferences.update_from_verified_manual_decisions(run_id) is None
        original_hash = sha256((source / "one.jpg").read_bytes()).hexdigest()
        assert catalog.connection.execute("SELECT count(*) FROM local_preference_votes").fetchone()[0] == 0
    finally:
        catalog.close()

    reopened = SessionCatalog(path)
    try:
        assert len(reopened.list_runs()) == 5
        for run_id in run_ids:
            _, records, settings = reopened.load_run_snapshot(run_id)
            assert settings.learn_preferences is False
            assert records[0].decision.override is False
            assert records[0].decision.revision == 2
            assert records[0].decision.auto_keep is False
            assert records[0].decision.machine_rank is None
            assert reopened.preferences.get_for_run(run_id) is None
            edit(reopened, run_id, None, action="undo")
            assert reopened.load_run(run_id)[0].decision.override is True
            assert reopened.preferences.update_from_verified_manual_decisions(run_id) is None
        assert reopened.connection.execute("SELECT count(*) FROM local_preference_votes").fetchone()[0] == 0
        assert sha256((source / "one.jpg").read_bytes()).hexdigest() == original_hash
    finally:
        reopened.close()
