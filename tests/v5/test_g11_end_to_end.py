"""V5 source integration across one real Qt session, using generated photos."""
from dataclasses import replace
from hashlib import sha256
import json

from PIL import Image
import pytest
from PySide6.QtWidgets import QMessageBox

from otis_culling.app import MainWindow
from otis_culling.culling import merge_review
from otis_culling.desktop.transfer_dialog import TransferPlanDialog
from otis_culling.models import health, isolated_face, variant_landmarks
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.storage.observation_cache import SAVED_MEASUREMENT_SIGNATURE


def synthetic_model_identity(tmp_path, monkeypatch):
    models = tmp_path / "model-fixtures"
    models.mkdir()
    providers = {"face": "CPU", "blink": "CPUExecutionProvider", "yunet": "OpenCV CPU",
                 "pose": "MediaPipe CPU", "hand": "MediaPipe CPU"}
    files = {name: models / (name + ".fixture") for name in providers}
    for name, path in files.items():
        payload = name.encode()
        path.write_bytes(payload)
        if name in {"face", "blink"}:
            path.with_name(path.name + ".manifest.json").write_text(json.dumps({
                "model_id": name, "sha256": sha256(payload).hexdigest(),
                "license": "Apache-2.0", "preprocess_version": "rgb-v1",
            }), encoding="utf-8")

    from otis_culling import face
    monkeypatch.setattr(face, "default_model_paths", lambda: (files["face"], files["blink"]))

    def health_entries(settings, *, probe, **kwargs):
        return [dict(name=name, path=str(path), required=True, status="OK",
                     provider=providers[name] if probe else None, sha256=sha256(path.read_bytes()).hexdigest())
                for name, path in files.items()] + [dict(name="parser", required=False, status="MISSING")]

    monkeypatch.setattr(health, "check_model_health", health_entries)
    return files, lambda settings, **kwargs: health_entries(settings, probe=True)


@pytest.fixture
def synthetic_album(qtbot, tmp_path, monkeypatch):
    for name in ("LOCALAPPDATA", "APPDATA"):
        directory = tmp_path / name.lower()
        directory.mkdir()
        monkeypatch.setenv(name, str(directory))
    jpg = tmp_path / "jpg"
    raw = tmp_path / "raw"
    jpg.mkdir()
    raw.mkdir()
    a, b, c = (jpg / f"{name}.jpg" for name in "abc")
    for path, color in ((a, (15, 15, 15)), (b, (25, 155, 60)), (c, (185, 90, 110))):
        Image.new("RGB", (96, 80), color).save(path)
    xmp = raw / "a.xmp"
    xmp.write_text("sidecar", encoding="utf-8")

    calls = []

    class SyntheticFaces:
        def __init__(self, *args, **kwargs):
            pass

        def analyze(self, rgb):
            calls.append(("face", rgb.shape))
            return {"eye_status": "UNKNOWN", "face_count": 0, "issues": []}

        def close(self):
            pass

    def measure_pose(record, rgb, *, should_cancel=None):
        calls.append(("pose", rgb.shape))
        record.quality_evidence["variant_observation"] = {
            "version": 1, "status": "MEASURED", "people": [],
            "size": [int(rgb.shape[1]), int(rgb.shape[0])],
        }

    monkeypatch.setattr(isolated_face, "IsolatedFaceAnalyzer", SyntheticFaces)
    monkeypatch.setattr(variant_landmarks, "measure_variants", measure_pose)
    models, preflight = synthetic_model_identity(tmp_path, monkeypatch)
    window = MainWindow(tmp_path / "profile", workflow_version=3, model_health_provider=preflight)
    qtbot.addWidget(window)
    window.resize(1320, 820)
    window.show()
    window.mode.setCurrentIndex(2)
    window.set_source_folder(jpg)
    window.set_raw_folder(raw)
    configure = window.profiles.configure_run
    monkeypatch.setattr(window.profiles, "configure_run",
                        lambda settings: replace(configure(settings), dark_warning_enabled=False))
    return window, (a, b, c, xmp), calls, configure, models


def run_album(window, qtbot):
    assert window.analyze_button.isEnabled()
    window.analyze_button.click()
    qtbot.waitUntil(lambda: window.analysis_finished and not window._active_workers(), timeout=20000)
    run, = window.session_catalog.list_runs()
    assert window._active_catalog_run_id == run.run_id
    assert run.total == 3
    return run


def rows_by_name(rows):
    return {row.asset.path.name: row for row in rows}


def assert_pair(rows, left, right, rejected):
    by_id = {row.asset.asset_id: row for row in rows}
    for key in (left, right):
        row = by_id[key]
        assert row.decision.override is True
        assert row.quality_evidence[merge_review.PAIR] == sorted((left, right))
        assert row.quality_evidence[merge_review.PROTECT] is True
        assert merge_review.PLAN not in row.quality_evidence
    assert by_id[rejected].decision.override is False
    assert merge_review.PAIR not in by_id[rejected].quality_evidence
    assert [row.asset.asset_id for row in merge_review.merge_partners(rows, by_id[left])] == [right]


def test_raw_review_refilter_reopen_and_verified_background_copy(synthetic_album, qtbot, tmp_path, monkeypatch):
    window, sources, calls, configure, _ = synthetic_album
    a, b, c, xmp = sources
    source_before = capture_source_fingerprints(sources)
    entry = run_album(window, qtbot)
    initial = rows_by_name(window.session_catalog.load_run(entry.run_id))
    for row in initial.values():
        assert row.status == "OK"
        assert row.quality_evidence["raw_evidence_v5"]["version"] == 5
        assert row.quality_evidence["variant_observation"]["status"] == "MEASURED"
        assert row.quality_evidence[SAVED_MEASUREMENT_SIGNATURE]["models"]["pose"]
        assert row.quality_evidence["policy_result"]
    assert initial[a.name].asset.companions == (xmp,)
    assert "DARK_IMAGE" not in initial[a.name].decision.issues
    left, right, rejected = (initial[path.name].asset.asset_id for path in (a, b, c))
    assert window.set_manual_choice(rejected, False) == 1
    assert window.keep_pair_as_merge_sources(left, right) == 2
    assert_pair(window.session_catalog.load_run(entry.run_id), left, right, rejected)

    assert window.undo_review() == 2
    undone = rows_by_name(window.session_catalog.load_run(entry.run_id))
    assert all(undone[p.name].decision.override is None for p in (a, b))
    assert all(merge_review.PAIR not in undone[p.name].quality_evidence for p in (a, b))
    assert undone[c.name].decision.override is False
    assert window.redo_review() == 2
    assert_pair(window.session_catalog.load_run(entry.run_id), left, right, rejected)

    measured = tuple(calls)
    assert len([call for call in measured if call[0] == "face"]) == 3
    assert len([call for call in measured if call[0] == "pose"]) == 3
    monkeypatch.setattr(window.profiles, "configure_run",
                        lambda settings: replace(configure(settings), dark_warning_enabled=True))
    assert window.refilter_saved_run() is True, window.status_label.text()
    assert tuple(calls) == measured
    assert [row.run_id for row in window.session_catalog.list_runs()] == [entry.run_id]
    _, saved, settings = window.session_catalog.load_run_snapshot(entry.run_id)
    assert settings.dark_warning_enabled
    assert "DARK_IMAGE" in rows_by_name(saved)[a.name].decision.issues
    assert_pair(saved, left, right, rejected)

    generation = window._live_generation
    window.reopen_history_entry(entry)
    qtbot.waitUntil(lambda: window._history_load_worker is None, timeout=10000)
    assert window._history_active, (window.last_error, window.status_label.text())
    window.grid.viewport().repaint()
    def history_ready():
        assert not window._history_loading and not window._active_workers(), (
            window.status_label.text(), window.grid.isVisible(), window.grid.history_visible_ids(),
            {row.asset.path.name: len(row.thumbnail_png) for row in window.model.analyses}, window.last_error,
        )
    qtbot.waitUntil(history_ready, timeout=10000)
    assert window._live_generation == generation + 1
    assert window._active_catalog_run_id == entry.run_id and tuple(calls) == measured
    assert_pair(window.model.analyses, left, right, rejected)

    output = tmp_path / "output"
    plans = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)

    def complete_dialog(dialog):
        assert dialog.run_id == entry.run_id
        assert dialog.task_manager is window.task_manager
        dialog.mode_box.setCurrentText("COPY")
        dialog.destination_edit.setText(str(output))
        dialog.folder_name.setText("kept")
        assert dialog.preview_plan(), dialog.summary_label.text()
        plans.append(dialog.plan)
        assert dialog.confirm_copy(), dialog.summary_label.text()
        assert dialog.copy_worker is None
        return dialog.result()

    monkeypatch.setattr(TransferPlanDialog, "exec", complete_dialog)
    window.open_transfer()
    plan, = plans
    assert window._transfer_dialog is None
    qtbot.waitUntil(lambda: not window.task_manager.running(), timeout=10000)
    event, = (row for row in window.task_manager.notifications() if row["kind"] == "copy")
    assert (event["status"], event["run_id"], event["copied"]) == ("COMMITTED", entry.run_id, 3)
    assert plan.dest_root.is_relative_to(output)
    assert {member.source_path for member in plan.members} == {a, b, xmp}
    published = {path for path in output.rglob("*") if path.is_file()}
    assert published == {member.destination_path for member in plan.members}
    for member in plan.members:
        actual = capture_source_fingerprints((member.destination_path,))
        assert actual[str(member.destination_path)]["sha256"] == source_before[str(member.source_path)]["sha256"]
    assert capture_source_fingerprints(sources) == source_before
    assert not window._active_workers(include_source_card=True)
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible() and window._review_history_closed)


@pytest.mark.parametrize("changed", ["sidecar", "model"])
def test_stale_provenance_refilter_does_not_write_result_or_commit_notification(synthetic_album, qtbot, changed):
    window, sources, calls, _, models = synthetic_album
    entry = run_album(window, qtbot)
    db = window.session_catalog.connection
    query = "SELECT asset_id,payload_json FROM run_photo_snapshots WHERE run_id=? ORDER BY asset_id"
    before = [tuple(row) for row in db.execute(query, (entry.run_id,))]
    measured = tuple(calls)
    path = sources[-1] if changed == "sidecar" else models["pose"]
    path.write_bytes(b"changed provenance")
    assert window.refilter_saved_run() is False
    assert window._active_catalog_run_id == entry.run_id
    assert [tuple(row) for row in db.execute(query, (entry.run_id,))] == before
    assert [row.run_id for row in window.session_catalog.list_runs()] == [entry.run_id]
    assert not any(row["kind"] == "refilter" for row in window.task_manager.notifications())
    assert tuple(calls) == measured
