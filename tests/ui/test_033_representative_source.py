import pytest
from PIL import Image

from otis_culling.app import MainWindow
from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision, disposition
from otis_culling.culling.groups import DuplicateService
from otis_culling.desktop.scene_review import SceneReviewDialog
from otis_culling.engine import PhotoAnalysis
from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
from otis_culling.sources.fingerprints import capture_source_fingerprints


@pytest.mark.parametrize("invalid", ["pair", "stale", "unreadable", "history_mismatch"])
def test_unavailable_source_cannot_replace_previous_keep_lock(qtbot, tmp_path, invalid):
    window = MainWindow(data_dir=tmp_path/"cache", workflow_version=3)
    qtbot.addWidget(window)
    settings = snapshot_settings(CullingSettings(workflow_version=3), factory_snapshot("automatic"))
    rows = []
    for key in ("a", "b"):
        path = tmp_path / (key + ".jpg")
        Image.new("RGB", (160,160), "#525665").save(path)
        row = PhotoAnalysis(PhotoAsset(key, path, tmp_path, path.name), PhotoDecision(key),
                            phash=bytes(32), color_signature=(8., 10., 12.), sharpness=80,
                            workflow_version=3, face_count=1, eye_status="OPEN")
        row.face_evidence["face_observations"] = [{
            "face_id": "face-0", "significance": "SUBJECT", "face_region": [.4, .2, .2, .3],
            "validity": "VALID", "eye_status": "OPEN", "head_direction": "FRONT",
            "normalized_face_blur": .2, "left_ear": .28, "right_ear": .27,
            "visibility": {"left_eye": "CLEAR", "right_eye": "CLEAR", "nose": "CLEAR", "mouth": "CLEAR"},
        }]
        row.source_fingerprints = capture_source_fingerprints((path,))
        rows.append(row)
    good, bad = rows
    good.decision.set_manual(True)
    DuplicateService().apply_groups(rows, settings)
    assert good.decision.override is True and disposition(good) == "keep"
    assert all(r.quality_evidence["burst_v3"]["representative_id"] == "a" for r in rows)
    if invalid == "pair":
        bad.asset.pair_conflict = True
        bad.decision.issues.add("PAIR_CONFLICT")
    elif invalid == "stale":
        bad.quality_evidence["source_requires_reanalysis"] = True
    elif invalid == "unreadable":
        bad.status = "UNREADABLE"
    window.model.replace(rows)
    window.settings = settings
    run = window.session_catalog.record_run(tmp_path, None, source_mode="JPG_PLUS_RAW", records=rows, settings=settings)
    window._active_catalog_run_id = run.run_id
    window.analysis_finished = True

    dialog = SceneReviewDialog(rows, group_id=good.decision.group_id, initial_asset_id="b",
        current_records=lambda: window.model.analyses, on_representative=window.choose_representative,
        on_set_decision=window.set_manual_choice, on_undo=window.undo_review, on_redo=window.redo_review, parent=window)
    qtbot.addWidget(dialog)
    dialog.show()
    if invalid == "history_mismatch":
        window._history_active = True
        bad.asset.path.unlink()
        window._history_stale(bad.asset.asset_id)
    assert window.choose_representative("b") == 0
    qtbot.waitUntil(lambda: not dialog.choose.isEnabled(), timeout=1500)
    _, persisted, _ = window.session_catalog.load_run_snapshot(run.run_id)
    for items in (window.model.analyses, persisted):
        assert [r.decision.override for r in items] == [True, None]
        assert [disposition(r) for r in items].count("keep") == 1
        assert all(r.quality_evidence["burst_v3"]["representative_id"] == "a" for r in items)
    dialog.close()
    window.close()
