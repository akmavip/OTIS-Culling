"""Drive the Windows-facing per-scene preference controls through the catalog."""
import base64
from io import BytesIO
from PIL import Image
from PySide6.QtWidgets import QMessageBox, QPushButton

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.desktop.preferences_dialog import PreferencesDialog
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.storage.session_catalog import SessionCatalog


def test_explicit_pair_undo_genre_and_forget(qtbot, tmp_path, monkeypatch):
    catalog = SessionCatalog(tmp_path / "sessions.db")
    try:
        records = []
        for name, color in (("A", "white"), ("B", "blue")):
            path = tmp_path / (name + ".png")
            Image.new("RGB", (80, 60), color).save(path)
            asset = PhotoAsset(name, path, tmp_path, path.name)
            eye = BytesIO()
            Image.new("RGB", (60, 20), color).save(eye, format="JPEG")
            face = {"face_id": "face-A", "pitch": 13., "head_direction": "FRONT", "validity": "VALID",
                    "face_width_px": 100, "left_ear": .20, "right_ear": .20,
                    "eye_crop_jpeg": base64.b64encode(eye.getvalue()).decode(),
                    "visibility": {"left_eye": "CLEAR", "right_eye": "CLEAR"}}
            records.append(PhotoAnalysis(
                asset, PhotoDecision(name, group_id="scene"), sharpness=40.,
                source_fingerprints=capture_source_fingerprints([path]),
                face_evidence={"face_observations": [face]},
                quality_evidence={"burst_v3": {"scene_id": "scene"}}))
        run = catalog.record_run(tmp_path, None, source_mode="JPG_PLUS_RAW", records=records,
                                 settings=CullingSettings(workflow_version=3)).run_id
        dialog = PreferencesDialog(catalog, run)
        qtbot.addWidget(dialog)
        panel = dialog.studio
        panel.shoot.setText("Lễ cưới")
        def click(text):
            next(b for b in dialog.findChildren(QPushButton) if b.text() == text).click()
        click("Lưu tên buổi")
        click("Nhìn xuống do cúi đầu")
        assert catalog.preferences.studio.pitch_report().count == 1
        click("Hoàn tác nhãn mắt")
        assert catalog.preferences.studio.pitch_report().count == 0
        from otis_culling.models.face_observations import classify_face_observations
        face = dict(records[0].face_evidence["face_observations"][0])
        defaults = CullingSettings(workflow_version=3)
        assert classify_face_observations([face], defaults)["eye_status"] == "OPEN"
        from dataclasses import replace
        assert classify_face_observations([face], replace(defaults, studio_pitch_deg=12.))["eye_status"] == "HEAD_DOWN"
        face["visibility"]["right_eye"] = "UNCERTAIN"
        assert classify_face_observations([face], replace(defaults, studio_pitch_deg=12.))["eye_status"] == "UNKNOWN"
        panel.genre.setCurrentIndex(panel.genre.findData("reportage"))
        panel.genre.activated.emit(panel.genre.currentIndex())
        click("Ưa ảnh phải")
        assert catalog.preferences.studio.evaluate("reportage").count == 1
        assert len(catalog.load_run(run)) == 2
        assert all(r.decision.override is None for r in catalog.load_run(run))
        assert panel.ranking.count() == 2
        assert "1/300 cặp" in panel.pair_progress.text()
        click("Hoàn tác chọn cặp")
        assert catalog.preferences.studio.evaluate("reportage").count == 0
        click("Ưa ảnh trái")
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
        dialog.reset_button.click()
        assert not catalog.preferences.studio.shoot(run)
        assert catalog.preferences.studio.genre(run, "scene") == "formal"
        assert catalog.preferences.studio.evaluate("reportage").count == 0
    finally:
        catalog.close()
