from otis_culling.app import MainWindow
from otis_culling.desktop.profile_editor import ProfileEditor
from otis_culling.otis_profiles import FACTORY


def test_editing_and_reset_are_drafts_until_save(qtbot, tmp_path):
    win = MainWindow(tmp_path, workflow_version=3)
    qtbot.addWidget(win)
    dlg = ProfileEditor(win.profiles, 1)
    qtbot.addWidget(dlg)
    dlg.inputs["minimum_eye_openness"].setValue(.16)
    assert "0.13 EAR → 0.16 EAR" in dlg.changes.toPlainText()
    assert win.profiles.snapshot()["params"]["minimum_eye_openness"] == .13
    dlg.reset()
    assert dlg.draft() == dlg.original
    dlg.inputs["duplicate_sensitivity"].setValue(20)
    dlg.reject()
    assert win.profiles.store.default() == (FACTORY, "less_review")


def test_named_profile_and_mode_source_selection(qtbot, tmp_path):
    win = MainWindow(tmp_path, workflow_version=3)
    qtbot.addWidget(win)
    controller = win.profiles
    draft = controller.snapshot()
    draft["params"].update(duplicate_sensitivity=20)
    key = controller.store.save(draft, "Chân dung")
    controller.refresh()
    controller.profile_box.setCurrentIndex(controller.profile_box.findData(key))
    # v11.19 retired automatic from the picker but retained archived snapshots.
    assert controller.mode_box.findData("automatic") == -1
    assert controller.store.snapshot(key, "automatic")["rules"]["EYES_CLOSED"]["action"] == "reject"
    controller.mode_box.setCurrentIndex(controller.mode_box.findData("cautious"))
    assert controller.snapshot()["mode"] == "cautious"
    assert controller.snapshot()["params"]["duplicate_sensitivity"] == 20
    assert controller.store.default() == (FACTORY, "less_review")


def test_preview_cancel_and_explicit_apply(qtbot, tmp_path, monkeypatch):
    from copy import deepcopy
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QDialog
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.otis_profiles import snapshot_settings

    win = MainWindow(tmp_path / "app", workflow_version=3)
    qtbot.addWidget(win)
    path = tmp_path / "portrait.jpg"
    from PIL import Image
    Image.new("RGB", (32, 32)).save(path)
    asset = PhotoAsset("test", path, tmp_path, path.name)
    record = PhotoAnalysis(asset=asset, decision=PhotoDecision("test"), workflow_version=3)
    settings = snapshot_settings(win.settings, win.profiles.snapshot())
    entry = win.session_catalog.record_run(tmp_path, None, source_mode=settings.source_mode, records=[record], settings=settings)
    win.settings = settings
    win.model.replace([record])
    win._active_catalog_run_id = entry.run_id
    win.source_folder = tmp_path
    win.analysis_finished = True
    editor = ProfileEditor(win.profiles, 0)
    qtbot.addWidget(editor)
    editor.inputs["duplicate_sensitivity"].setValue(20)
    def verified(settings, *, require_current_evidence):
        assert require_current_evidence
        new = deepcopy(record)
        new.quality_evidence["policy_result"] = {
            "action":"reject", "winning":"EYES_CLOSED", "rules":[], "needs_reanalysis":[],
        }
        return [new]
    monkeypatch.setattr(win, "_verified_reclassification", verified)
    def close_preview(accept):
        def finish():
            modal = QApplication.activeModalWidget()
            assert isinstance(modal, QDialog) and modal.windowTitle() == "Xem trước tác động"
            (modal.accept if accept else modal.reject)()
        QTimer.singleShot(1, finish)
        editor.preview()
    close_preview(False)
    _, records, stored = win.session_catalog.load_run_snapshot(entry.run_id)
    assert records[0].decision.revision == 0 and stored.duplicate_sensitivity == 50
    close_preview(True)
    _, records, stored = win.session_catalog.load_run_snapshot(entry.run_id)
    assert records[0].decision.revision == 1 and stored.duplicate_sensitivity == 20
    assert win.profiles.snapshot()["params"]["duplicate_sensitivity"] == 50


def test_editing_a_profile_does_not_open_album_files_until_explicit_preview(qtbot, tmp_path, monkeypatch):
    from pathlib import Path
    from PIL import Image
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    win = MainWindow(tmp_path/"state", workflow_version=3)
    qtbot.addWidget(win)
    import numpy as np
    texture = np.random.default_rng(5).integers(32, 170, (150, 150, 3), dtype=np.uint8)
    records = []
    for i in range(2):
        path = tmp_path / f"pose-{i}.jpg"
        Image.fromarray(texture + i * 3).save(path, quality=90)
        photo = PhotoAnalysis(PhotoAsset(str(i), path, tmp_path, path.name, captured_at=100+i),
                              PhotoDecision(str(i)), phash=bytes(32), color_signature=(90.,110.,140.),
                              eye_status="UNKNOWN", face_count=1)
        photo.face_evidence["face_observations"] = [
            dict(face_region=[.02,.34,.028,.04], validity="VALID", face_width_px=25)]
        photo.quality_evidence["variant_observation"] = dict(version=1, status="MEASURED",
            people=[dict(region=[.3,.12,.4,.8], center=[.5,.52], pose={})])
        photo.source_fingerprints = capture_source_fingerprints((path,))
        records.append(photo)
    win.model.replace(records)
    run = win.session_catalog.record_run(tmp_path, None, source_mode="JPG_PLUS_RAW", records=records, settings=win.settings)
    win._active_catalog_run_id = run.run_id
    win.analysis_finished = True
    paths = {r.asset.path for r in records}
    reads = []
    real_open = Path.open

    def track_open(path, *args, **kwargs):
        if path in paths:
            reads.append(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", track_open)
    editor = ProfileEditor(win.profiles, 0)
    qtbot.addWidget(editor)
    editor.show()
    editor.inputs["duplicate_sensitivity"].setValue(80)
    qtbot.wait(750)
    editor.reject()
    assert not reads
