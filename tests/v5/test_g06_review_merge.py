"""D10 pending merge-source pairs in a durable review session."""
from pathlib import Path
import shutil
import sqlite3

from PIL import Image
from PySide6.QtCore import Qt
import pytest

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.culling import merge_review
from otis_culling.desktop.detail_dialog import PhotoDetailDialog
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints


PAIR_KEY = "merge_manual_pair_v1"


@pytest.fixture
def pending_pair_session(qtbot, tmp_path):
    root = tmp_path / "album"
    root.mkdir()
    rows = []
    for name in ("a", "b", "c"):
        path = root / f"{name}.jpg"
        Image.new("RGB", (48, 32), (70, 120, 160)).save(path)
        asset = PhotoAsset(name, path, root, path.name, width=48, height=32)
        rows.append(PhotoAnalysis(asset, PhotoDecision(name, auto_keep=True, group_id="S-pair"),
                                  status="OK", workflow_version=3,
                                  source_fingerprints=capture_source_fingerprints((path,))))
    window = MainWindow(data_dir=tmp_path / "profile", workflow_version=3)
    qtbot.addWidget(window)
    window.source_folder = root
    window._selected_jpg = root
    entry = window.session_catalog.record_run(root, None, source_mode="JPG_PLUS_RAW", records=rows,
                                              settings=window.settings)
    window._active_catalog_run_id = entry.run_id
    window.analysis_finished = True
    window._preview_assets = [row.asset for row in rows]
    window.model.replace(rows)
    return window, entry


def selected(rows):
    return {row.asset.asset_id: row for row in rows}


def assert_pair(rows):
    a, b, c = (rows[name] for name in "abc")
    for row in (a, b):
        assert row.decision.override is True
        assert row.quality_evidence[PAIR_KEY] == ["a", "b"]
        assert row.quality_evidence[merge_review.PROTECT] is True
        assert not row.quality_evidence.get(merge_review.PLAN)
        assert not row.quality_evidence.get(merge_review.REQUESTED)
    assert c.decision.override is None
    assert not c.quality_evidence.get(merge_review.PROTECT)
    assert merge_review.merge_partners(rows.values(), a) == [b]
    assert merge_review.merge_partners(rows.values(), b) == [a]
    assert merge_review.merge_partners(rows.values(), c) == []


def test_keep_exact_pair_persists_and_supports_one_durable_undo_redo(pending_pair_session):
    window, entry = pending_pair_session
    assert window.keep_pair_as_merge_sources("b", "a") == 2
    assert_pair(selected(window.model.analyses))
    saved = selected(window.session_catalog.load_run(entry.run_id))
    assert_pair(saved)
    assert window.keep_pair_as_merge_sources("a", "b") == 0
    assert window.keep_pair_as_merge_sources("a", "c") == 0
    assert selected(window.session_catalog.load_run(entry.run_id)) == saved
    assert window.undo_review() == 2
    restored = selected(window.session_catalog.load_run(entry.run_id))
    assert all(row.decision.override is None for row in restored.values())
    assert all(PAIR_KEY not in row.quality_evidence for row in restored.values())
    assert window.redo_review() == 2
    assert_pair(selected(window.session_catalog.load_run(entry.run_id)))


def test_pending_pair_refuses_stale_source_and_protected_member(pending_pair_session):
    window, entry = pending_pair_session
    before = selected(window.session_catalog.load_run(entry.run_id))
    old = window.model.find("a")
    Path(old.asset.path).write_bytes(b"changed")
    assert window.keep_pair_as_merge_sources("a", "b") == 0
    window.model.find("b").quality_evidence[merge_review.PROTECT] = True
    assert window.keep_pair_as_merge_sources("b", "c") == 0
    assert selected(window.session_catalog.load_run(entry.run_id)) == before
    assert window.undo_review() == 0


def test_pending_pair_decline_and_restore_protects_both_together(pending_pair_session):
    window, entry = pending_pair_session
    assert window.keep_pair_as_merge_sources("a", "b") == 2
    assert window.set_manual_choice("a", False) == 2
    declined = selected(window.session_catalog.load_run(entry.run_id))
    for key in "ab":
        assert declined[key].decision.override is False
        assert not declined[key].quality_evidence.get(merge_review.PROTECT)
        assert declined[key].quality_evidence[PAIR_KEY] == ["a", "b"]
    assert window.set_manual_choice("a", True) == 2
    assert_pair(selected(window.session_catalog.load_run(entry.run_id)))


def test_pending_pair_catalog_failure_rolls_back_both_decisions_and_undo(pending_pair_session, monkeypatch):
    window, entry = pending_pair_session
    before = selected(window.session_catalog.load_run(entry.run_id))
    original = window.session_catalog.update_decisions

    def fail_after_write(*args, **kwargs):
        original(*args, **kwargs)
        raise sqlite3.OperationalError("injected commit failure")

    monkeypatch.setattr(window.session_catalog, "update_decisions", fail_after_write)
    assert window.keep_pair_as_merge_sources("a", "b") == 0
    assert all(row.decision.override is None for row in window.model.analyses)
    assert all(PAIR_KEY not in row.quality_evidence for row in window.model.analyses)
    assert selected(window.session_catalog.load_run(entry.run_id)) == before
    assert window.undo_review() == 0


def test_pending_pair_survives_refilter_and_reopening_same_run(pending_pair_session, qtbot, monkeypatch):
    from otis_culling.models import health

    monkeypatch.setattr(health, "check_model_health", lambda *args, **kwargs: [])
    window, entry = pending_pair_session
    assert window.keep_pair_as_merge_sources("a", "b") == 2
    assert window.refilter_saved_run() is True
    assert [run.run_id for run in window.session_catalog.list_runs()] == [entry.run_id]
    assert_pair(selected(window.session_catalog.load_run(entry.run_id)))
    window.show()
    window.reopen_history_entry(entry)
    qtbot.waitUntil(lambda: not window._history_loading and not window._active_workers(), timeout=10000)
    assert_pair(selected(window.model.analyses))
    assert window.undo_review() == 2
    assert window.redo_review() == 2
    assert_pair(selected(window.session_catalog.load_run(entry.run_id)))


def test_relink_preserves_exact_pair_and_forgetting_cascades_pair_history(pending_pair_session, tmp_path):
    window, entry = pending_pair_session
    assert window.keep_pair_as_merge_sources("a", "b") == 2
    catalog = window.session_catalog
    db = catalog.connection
    assert db.execute("SELECT COUNT(*) FROM ui_review_merge WHERE run_id=?", (entry.run_id,)).fetchone()[0] == 1
    moved = tmp_path / "relinked"
    shutil.copytree(entry.source_root, moved)
    assert catalog.relink(entry.run_id, jpg_root=moved).source_root == moved
    saved = selected(catalog.load_run(entry.run_id))
    assert_pair(saved)
    assert all(row.asset.path.parent == moved for row in saved.values())
    assert catalog.forget(entry.run_id)
    assert db.execute("SELECT COUNT(*) FROM ui_review_merge WHERE run_id=?", (entry.run_id,)).fetchone()[0] == 0


def test_manual_face_plan_can_use_exact_pending_pair_but_cannot_replace_a_member(pending_pair_session):
    window, entry = pending_pair_session
    assert window.keep_pair_as_merge_sources("a", "b") == 2
    rows = list(window.model.analyses)
    for row in rows:
        row.face_regions = [[.2, .3, .25, .3]]
    face = {"face_id": "face-0", "face_region": [.2, .3, .25, .3]}

    def plan(donor):
        return {"base": "a", "assignments": [merge_review.assignment(face, donor, face, "MANUAL")]}

    before = selected(window.session_catalog.load_run(entry.run_id))
    with pytest.raises(ValueError, match="nguồn ghép"):
        merge_review.save_plan(window.session_catalog, entry.run_id, rows, window.settings, plan("c"))
    assert selected(window.session_catalog.load_run(entry.run_id)) == before
    merge_review.save_plan(window.session_catalog, entry.run_id, rows, window.settings, plan("b"))
    saved = selected(window.session_catalog.load_run(entry.run_id))
    assert merge_review.current_plan(saved.values()) == plan("b")
    assert saved["a"].quality_evidence[PAIR_KEY] == saved["b"].quality_evidence[PAIR_KEY] == ["a", "b"]
    assert merge_review.merge_partners(saved.values(), saved["a"]) == [saved["b"]]
    assert not saved["c"].quality_evidence.get(merge_review.PROTECT)


def test_stale_source_blocks_reapplying_pending_pair_on_redo(pending_pair_session):
    window, entry = pending_pair_session
    assert window.keep_pair_as_merge_sources("a", "b") == 2
    assert window.undo_review() == 2
    window.model.find("b").asset.path.write_bytes(b"changed after undo")
    assert window.redo_review() == 0
    saved = selected(window.session_catalog.load_run(entry.run_id))
    assert all(row.decision.override is None and PAIR_KEY not in row.quality_evidence for row in saved.values())


def test_detail_pair_button_targets_visible_pair_and_space_keeps_only_current(
        pending_pair_session, qtbot):
    window, _ = pending_pair_session
    a, b, c = (window.model.find(key) for key in "abc")
    a.decision.auto_keep = False
    a.quality_evidence["burst_v3"] = {"state": "REVIEW", "peer_id": "b"}
    pair_calls = []
    single_calls = []

    def keep_one(key, keep):
        single_calls.append((key, keep))
        a.decision.override = keep
        return 1

    def keep_pair(left, right):
        pair_calls.append((left, right))
        return 2

    dialog = PhotoDetailDialog([a, b, c], start_asset_id="a", on_set_decision=keep_one,
                               on_keep_pair=keep_pair, keep_only_keyboard=True)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.activateWindow()
    qtbot.waitUntil(dialog.isActiveWindow)
    assert dialog.keep_pair_button.isVisible()
    dialog.keep_pair_button.setFocus()
    qtbot.keyClick(dialog.keep_pair_button, Qt.Key.Key_Space)
    qtbot.keyClick(dialog.keep_pair_button, Qt.Key.Key_Space)
    assert single_calls == [("a", True)] and not pair_calls
    qtbot.mouseClick(dialog.keep_pair_button, Qt.MouseButton.LeftButton)
    assert pair_calls == [("a", "b")]
    dialog.compare_button.setChecked(False)
    assert dialog.keep_pair_button.isHidden()
    dialog.reject()
