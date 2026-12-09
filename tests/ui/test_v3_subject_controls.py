from otis_culling.app import SettingsDialog
from otis_culling.core import CullingSettings
from otis_culling.desktop.subject_controls import slope_text


def test_ear_and_tilt_controls_persist_independently(qtbot):
    dialog = SettingsDialog(CullingSettings(workflow_version=3))
    qtbot.addWidget(dialog)
    previous = dialog.eye.value()
    dialog.eye_threshold.slider.setValue(18)
    dialog.tilt.setChecked(True)
    dialog.tilt_tolerance.slider.setValue(10)
    result = dialog.apply()
    assert result.minimum_eye_openness == .18 and result.eye_sensitivity == previous
    assert result.intentional_tilt_deg == 5.7 and slope_text(10) == "17.6 %"


def test_scene_editor_from_detail_saves_intent_background_and_tilt_across_reopen(qtbot, monkeypatch, tmp_path):
    from PIL import Image
    from PySide6.QtWidgets import QDialog, QDialogButtonBox
    from otis_culling.app import MainWindow
    from otis_culling.core import PhotoAsset, PhotoDecision
    from otis_culling.desktop.detail_dialog import PhotoDetailDialog
    from otis_culling.desktop.subject_controls import SceneSubjectDialog
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.culling.groups import DuplicateService
    from otis_culling.storage.session_catalog import SessionCatalog

    root = tmp_path / "album"
    root.mkdir()
    path = root / "portrait.png"
    Image.new("RGB", (120,90), (80,110,100)).save(path)
    item = {"face_id":"face-0","face_region":[.2,.2,.3,.4],"face_width_px":60,"validity":"VALID",
            "left_ear":.18,"right_ear":.18,"head_direction":"SIDE","eye_gaze":"UNKNOWN",
            "visibility_measured":{"left_eye":"CLEAR","right_eye":"CLEAR"}}
    record = PhotoAnalysis(PhotoAsset("a", path, root, path.name), PhotoDecision("a",override=True), phash=bytes(32),
                           color_signature=(100.,)*6, face_evidence={"face_observations":[item],"review_only":True},
                           quality_evidence={"frame_tilt":{"measured_degrees":12.}})
    window = MainWindow(tmp_path / "app")
    qtbot.addWidget(window)
    window.settings = CullingSettings(workflow_version=3, tilt_enabled=True, intentional_tilt_deg=8)
    DuplicateService().apply_groups([record], window.settings)
    entry = window.session_catalog.record_run(root,None,source_mode="JPG_PLUS_RAW",records=[record],settings=window.settings)
    window._active_catalog_run_id = entry.run_id
    window.source_folder = root
    window.analysis_finished = True
    window.model.replace([record])
    def choose(dialog):
        dialog.intent.setCurrentIndex(dialog.intent.findData("GROUP"))
        dialog.role.setCurrentIndex(dialog.role.findData("BACKGROUND"))
        dialog.accept_tilt.click()
        dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()
        assert dialog.result() == QDialog.DialogCode.Accepted, dialog.error.text()
        return dialog.result()
    monkeypatch.setattr(SceneSubjectDialog,"exec",choose)
    detail = PhotoDetailDialog([record],start_asset_id="a",parent=window)
    qtbot.addWidget(detail)
    detail.subject_button.click()
    with_db = SessionCatalog(window.session_store.root / "sessions.db")
    try:
        saved, = with_db.load_run(entry.run_id)
        policy = saved.quality_evidence["subject_policy"]
        assert policy["intent"] == "GROUP" and policy["accept_tilt"]
        assert policy["roles"] == {"face-0":"BACKGROUND"}
        assert not {"TILT_WARNING","AWAY_FROM_CAMERA"}.intersection(saved.decision.issues)
        assert saved.decision.override is True and saved.decision.revision == 1
    finally:
        with_db.close()
        detail.reject()
        window.close()
