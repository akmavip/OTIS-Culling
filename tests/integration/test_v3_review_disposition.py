"""Resolved review choices govern live results, saved totals, and transfer eligibility."""
import pytest

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision, needs_review, record_outcome
from otis_culling.engine import PhotoAnalysis
from otis_culling.storage.session_catalog import SessionCatalog
from otis_culling.transfers.multi_root_copy import prepare_dual_root_copy
from otis_culling.transfers.preflight import TransferPreflightError


def record(root, name="photo", *, issues=(), state=None, auto=True, override=None, status="OK"):
    path = root / (name + ".jpg")
    path.write_bytes(b"synthetic fixture")
    row = PhotoAnalysis(PhotoAsset(name, path, root, path.name),
                        PhotoDecision(name, issues=set(issues), auto_keep=auto, override=override),
                        status=status)
    if state:
        row.quality_evidence["burst_v3"] = {"state": state}
    return row


@pytest.mark.parametrize("issues,state,auto,override,status,expected,review", [
    (["EYE_UNCERTAIN"], "SCENE", True, None, "OK", None, True),
    (["BLUR"], "SCENE", True, None, "OK", None, True),
    ([], "REVIEW", True, None, "OK", None, True),
    (["EYE_UNCERTAIN"], "REVIEW", True, True, "OK", True, False),
    (["EYE_UNCERTAIN"], "REVIEW", True, False, "OK", False, False),
    (["EYES_CLOSED", "HEAD_DOWN_EYE"], "REVIEW", False, None, "OK", False, False),
    (["DUPLICATE", "FACE_NOT_VISIBLE"], "CONFIRMED", True, None, "OK", True, False),
    (["DUPLICATE", "EYE_UNCERTAIN"], "CONFIRMED", False, None, "OK", False, False),
    (["PAIR_CONFLICT"], None, True, None, "OK", None, True),
    (["PAIR_CONFLICT"], "CONFIRMED", True, None, "OK", None, True),
    (["EYE_UNCERTAIN"], None, True, None, "OK", True, False),
    ([], "SCENE", True, None, "OK", True, False),
    ([], None, False, None, "UNREADABLE", False, False),
    ([], None, True, None, "UNSUPPORTED", None, False),
    ([], None, True, True, "PENDING", None, False),
])
def test_classifies_the_whole_record(tmp_path, issues, state, auto, override, status, expected, review):
    row = record(tmp_path, issues=issues, state=state, auto=auto, override=override, status=status)
    assert record_outcome(row) is expected
    assert needs_review(row) is review


def test_live_warning_before_grouping_and_retained_legacy_warning(tmp_path):
    row = record(tmp_path, issues=["EYE_UNCERTAIN"])
    row.workflow_version = 3
    assert needs_review(row)
    row.workflow_version = 2
    assert record_outcome(row) is True
    row.workflow_version = None
    row.quality_evidence["variant_observation"] = {"state": "UNAVAILABLE"}
    assert needs_review(row)
    row.quality_evidence["merge_protected"] = True
    assert record_outcome(row) is True


def test_catalog_migrates_legacy_v3_counts_and_preserves_payloads(tmp_path):
    root = tmp_path / "photos"
    root.mkdir()
    rows = [record(root, "clean"), record(root, "uncertain", issues=["EYE_UNCERTAIN"]),
            record(root, "scene", state="REVIEW"), record(root, "manual", state="REVIEW", override=True),
            record(root, "bad", status="UNREADABLE"), record(root, "raw", status="UNSUPPORTED")]
    db = tmp_path / "history.sqlite"
    catalog = SessionCatalog(db)
    saved = catalog.record_run(root, None, source_mode="JPG_PLUS_RAW", records=rows,
                               settings=CullingSettings(workflow_version=3))
    assert (saved.kept, saved.rejected, saved.review_count) == (2, 1, 2)
    # Simulate pre-0.3.1 snapshots with only the run settings or burst marker to identify v3.
    conn = catalog.connection
    conn.execute("UPDATE run_photo_snapshots SET payload_json=json_remove(payload_json,'$.workflow_version')")
    before = list(conn.execute("SELECT payload_json FROM run_photo_snapshots ORDER BY asset_id"))
    conn.execute("UPDATE session_catalog SET kept=4, rejected=1, review_count=0")
    conn.execute("DELETE FROM ui_migrations WHERE name='session_catalog_review_dispositions_v3'")
    catalog.close()
    for _ in range(2):
        catalog = SessionCatalog(db)
        entry, restored, settings = catalog.load_run_snapshot(saved.run_id)
        assert (entry.total, entry.kept, entry.rejected, entry.review_count) == (6, 2, 1, 2)
        assert {r.asset.asset_id for r in restored if needs_review(r)} == {"uncertain", "scene"}
        assert list(catalog.connection.execute("SELECT payload_json FROM run_photo_snapshots ORDER BY asset_id")) == before
        catalog.close()
    catalog = SessionCatalog(db)
    restored = catalog.load_run(saved.run_id)
    choice = next(r for r in restored if r.asset.asset_id == "uncertain")
    choice.decision.set_manual(True)
    assert catalog.update_decision(saved.run_id, choice)
    entry = catalog.list_runs()[0]
    assert (entry.kept, entry.review_count) == (3, 1)
    choice.decision.override = None
    catalog.update_decisions(saved.run_id, [choice])
    choice.decision.set_manual(False)
    catalog.update_decisions(saved.run_id, [choice])
    e = catalog.list_runs()[0]
    assert (e.kept, e.rejected, e.review_count) == (2, 2, 1)
    catalog.close()


@pytest.mark.parametrize("keep", [True, False])
def test_dual_root_plan_excludes_unresolved_until_a_manual_choice(tmp_path, keep):
    jpg, raw = tmp_path / "jpg", tmp_path / "raw"
    jpg.mkdir()
    raw.mkdir()
    row = record(jpg, state="REVIEW")
    with pytest.raises(TransferPreflightError, match="EMPTY_TRANSFER_SELECTION"):
        prepare_dual_root_copy(jpg, raw, tmp_path / "out", [row], expected_keep=keep)
    row.decision.set_manual(keep)
    plan = prepare_dual_root_copy(jpg, raw, tmp_path / "out", [row], expected_keep=keep)
    assert [member.source_path for member in plan.members] == [row.asset.path]


def test_old_writer_after_migration_invalidates_only_changed_catalog_totals(tmp_path):
    import sqlite3

    path = tmp_path / "history.db"
    catalog = SessionCatalog(path)
    item = record(tmp_path, issues=["EYE_UNCERTAIN"], state="SCENE")
    run = catalog.record_run(tmp_path, None, source_mode="JPG_PLUS_RAW", records=[item])
    # Another 0.3.0 process writes its own binary counts in the same transaction.
    with sqlite3.connect(path) as legacy:
        legacy.execute("""INSERT INTO session_catalog(run_id, source_root, raw_root, source_mode, total,
                          kept, rejected, created_at_utc, settings_json, project_id)
                          SELECT 'new-old', source_root, raw_root, source_mode, total, 1, 0,
                          created_at_utc, settings_json, project_id FROM session_catalog WHERE run_id=?""", (run.run_id,))
        legacy.execute("""INSERT INTO run_photo_snapshots SELECT 'new-old',asset_id,payload_json
                          FROM run_photo_snapshots WHERE run_id=?""", (run.run_id,))
    entries = {e.run_id: e for e in catalog.list_runs()}
    assert (entries["new-old"].kept, entries["new-old"].review_count) == (0, 1)
    with sqlite3.connect(path) as legacy:
        legacy.execute("""UPDATE run_photo_snapshots
                          SET payload_json=json_set(payload_json, '$.decision.override', json('false'))
                          WHERE run_id=?""", (run.run_id,))
        legacy.execute("UPDATE session_catalog SET kept=kept-1, rejected=rejected+1 WHERE run_id=?", (run.run_id,))
    # A new-process review can arrive before the history list has ever been refreshed.
    item.decision.set_manual(True)
    catalog.update_decision(run.run_id, item)
    entry, rows, _ = catalog.load_run_snapshot(run.run_id)
    assert record_outcome(rows[0]) is True
    assert (entry.kept, entry.rejected, entry.review_count) == (1, 0, 0)
    catalog.close()


def test_failed_enabled_face_check_is_review_and_restores_from_old_diagnostics(tmp_path):
    from otis_culling.engine import analyze_asset
    from PIL import Image

    class FailedProvider:
        def analyze(self, rgb):
            raise RuntimeError("fixture failed")

    item = record(tmp_path)
    Image.new("RGB", (80, 80), "#aaa").save(item.asset.path)
    opts = CullingSettings(workflow_version=3)
    current = analyze_asset(item.asset, opts, face_analyzer=FailedProvider())
    assert "FACE_CHECK_UNAVAILABLE" in current.decision.issues and needs_review(current)
    catalog = SessionCatalog(tmp_path / "history.db")
    for code, enabled, expect_review in [
        ("MODEL_WORKER_TERMINATED", True, True), ("MODEL_UNAVAILABLE", True, True),
        ("MODEL_PROVIDER_UNCALIBRATED_REVIEW_ONLY", True, False),
        ("VARIANT_MODEL_UNAVAILABLE", True, False), ("MODEL_WORKER_TIMEOUT", False, False),
    ]:
        item.diagnostics = [code]
        opts.eye_sensitivity = opts.blur_sensitivity = 67 if enabled else 0
        entry = catalog.record_run(tmp_path, None, source_mode="JPG_PLUS_RAW", records=[item], settings=opts)
        assert entry.review_count == int(expect_review)
        restored, = catalog.load_run(entry.run_id)
        assert needs_review(restored) is expect_review
        assert ("FACE_CHECK_UNAVAILABLE" in restored.decision.issues) is expect_review
    catalog.close()


@pytest.mark.parametrize("broken", ["settings", "json", "missing_fields", "version"])
def test_malformed_historical_run_does_not_block_others_and_can_be_repaired(tmp_path, broken):
    path = tmp_path / "review.db"
    store = SessionCatalog(path)
    photo = record(tmp_path, state="REVIEW")
    runs = [store.record_run(tmp_path, None, source_mode="JPG_PLUS_RAW", records=[photo]) for _ in range(2)]
    bad, good = [entry.run_id for entry in runs]
    db = store.connection
    original = db.execute("SELECT payload_json FROM run_photo_snapshots WHERE run_id=?", (bad,)).fetchone()[0]
    if broken == "settings":
        db.execute("UPDATE session_catalog SET settings_json='{' WHERE run_id=?", (bad,))
    elif broken == "version":
        db.execute("UPDATE run_photo_snapshots SET payload_json=json_set(payload_json,'$.workflow_version','oops') WHERE run_id=?", (bad,))
    else:
        db.execute("UPDATE run_photo_snapshots SET payload_json=? WHERE run_id=?", ("{" if broken == "json" else "{}", bad))
    db.execute("UPDATE session_catalog SET kept=1,rejected=0,review_count=0")
    db.execute("DELETE FROM ui_migrations")
    store.close()
    store = SessionCatalog(path)
    entries = {entry.run_id: entry for entry in store.list_runs()}
    assert (entries[bad].kept, entries[bad].review_count) == (1, 0)
    assert (entries[good].kept, entries[good].review_count) == (0, 1)
    assert needs_review(store.load_run(good)[0])
    store.connection.execute("UPDATE session_catalog SET settings_json=NULL WHERE run_id=?", (bad,))
    store.connection.execute("UPDATE run_photo_snapshots SET payload_json=? WHERE run_id=?", (original, bad))
    assert store.load_run_snapshot(bad)[0].review_count == 1
    store.close()


def test_native_caught_error_and_historical_exception_are_reviewed(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import sys
    import numpy as np
    from otis_culling.face import LocalFaceAnalyzer

    def fail(_):
        raise RuntimeError("synthetic detector exception")

    monkeypatch.setitem(sys.modules, "mediapipe", SimpleNamespace(
        Image=lambda **kwargs: object(), ImageFormat=SimpleNamespace(SRGB=1)))
    analyzer = LocalFaceAnalyzer()
    analyzer.available = True
    analyzer._detector = SimpleNamespace(detect=fail)
    result = analyzer.analyze(np.zeros((40, 40, 3), dtype=np.uint8))
    assert any(code.startswith("FACE_MODEL_ERROR:") for code in result["diagnostics"])

    row = record(tmp_path)
    catalog = SessionCatalog(tmp_path / "history.db")
    opts = CullingSettings(workflow_version=3)
    for status, detected, local, expected in [
        ("UNKNOWN", 0, ["RuntimeError:old native error"], True),
        ("NO_FACE", 0, ["RuntimeError:unrelated"], False),
        ("UNKNOWN", 1, ["RuntimeError:unrelated"], False),
        ("UNKNOWN", 0, [], False),
    ]:
        row.eye_status = status
        row.diagnostics = ["RuntimeError:other subsystem"]
        row.face_evidence = {"eye_status": status, "face_count": detected, "diagnostics": local}
        entry = catalog.record_run(tmp_path, None, source_mode=opts.source_mode, records=[row], settings=opts)
        assert entry.review_count == int(expected)
        assert needs_review(catalog.load_run(entry.run_id)[0]) is expected
    catalog.close()
