"""CM11: functional large image detail with bounded zoom, navigation, ROI evidence."""
from pathlib import Path
from PIL import Image
from PySide6.QtCore import Qt

from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.detail_dialog import PhotoDetailDialog


def _record(tmp_path,name):
    path=tmp_path/(name+".jpg")
    Image.new("RGB",(720,480),(70,120,160)).save(path)
    asset=PhotoAsset(name,path,tmp_path,path.name,width=720,height=480)
    return PhotoAnalysis(asset,PhotoDecision(name),status="OK")


def test_detail_navigation_zoom_and_fit(qtbot,tmp_path):
    items=[_record(tmp_path,"a"),_record(tmp_path,"b")]
    dialog=PhotoDetailDialog(items,start_asset_id="a")
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.active_asset_id=="a"
    assert dialog.current_zoom==1.0
    assert dialog.image_label.pixmap() is not None
    dialog.zoom_in()
    assert dialog.current_zoom==1.25
    dialog.next_photo()
    assert dialog.active_asset_id=="b"
    assert "b.jpg" in dialog.windowTitle()
    dialog.previous_photo()
    assert dialog.active_asset_id=="a"
    dialog.fit_to_window()
    assert dialog.current_zoom==1.0
    dialog.reject()


def test_detail_issue_labels_and_real_face_roi(qtbot,tmp_path):
    record=_record(tmp_path,"portrait")
    record.decision.issues.update({"BLUR","EYES_CLOSED","DUPLICATE"})
    record.face_regions=[(0.25,0.20,0.35,0.40)]
    dialog=PhotoDetailDialog([record],start_asset_id="portrait")
    qtbot.addWidget(dialog)
    dialog.show()
    assert "Trùng" in dialog.issues_label.text()
    assert "Mờ / rung" in dialog.issues_label.text()
    assert "Nhắm mắt" in dialog.issues_label.text()
    assert dialog.rendered_face_rectangles
    assert dialog.rendered_face_rectangles[0][2]>0
    dialog.reject()


def test_detail_esc_closes_and_keeps_source_read_only(qtbot,tmp_path):
    record=_record(tmp_path,"a")
    before=record.asset.path.read_bytes()
    dialog=PhotoDetailDialog([record],start_asset_id="a")
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.keyClick(dialog,Qt.Key.Key_Escape)
    assert not dialog.isVisible()
    assert record.asset.path.read_bytes()==before


def test_detail_crops_measured_pixels_and_selects_faces_by_keyboard(qtbot, monkeypatch, tmp_path):
    from PIL import ImageDraw
    from PySide6.QtWidgets import QComboBox, QLabel

    path = tmp_path / "colored-regions.png"
    image = Image.new("RGB", (256, 128), "#17aa32")
    draw = ImageDraw.Draw(image)
    draw.rectangle((32, 16, 63, 47), fill="#f22335")
    draw.rectangle((64, 16, 95, 47), fill="#235df2")
    draw.rectangle((160, 64, 223, 95), fill="#d52ace")
    image.save(path)
    before = path.read_bytes()
    rec = PhotoAnalysis(
        PhotoAsset("regions", path, tmp_path, path.name),
        PhotoDecision("regions", issues={"BLUR", "EYES_CLOSED", "DUPLICATE"}),
        face_regions=[(0.125, 0.125, 0.25, 0.25), (0.625, 0.5, 0.25, 0.25), (-0.2, 0.1, 0.4, 0.5)],
    )
    dialog = PhotoDetailDialog([rec], start_asset_id="regions", focus_issue="EYES_CLOSED")
    qtbot.addWidget(dialog)
    dialog.show()

    inset = dialog.findChild(QLabel, "face-evidence-preview")
    selector = dialog.findChild(QComboBox, "face-evidence-selector")
    assert inset is not None and inset.isVisible()
    assert selector is not None and selector.count() == 2
    first = inset.pixmap().toImage()
    assert first.width() > 64
    assert first.width() == 2 * first.height()
    assert first.pixelColor(first.width() // 4, first.height() // 2).name() == "#f22335"
    assert first.pixelColor(first.width() * 3 // 4, first.height() // 2).name() == "#235df2"

    def source_must_not_reload(*args, **kwargs):
        raise AssertionError("Select an inset using the preview already in memory")

    monkeypatch.setattr(dialog.thumbnails, "get", source_must_not_reload)
    selector.setFocus()
    qtbot.keyClick(selector, Qt.Key.Key_Down)
    assert selector.currentIndex() == 1
    second = inset.pixmap().toImage()
    assert second.size() == first.size()
    assert second.pixelColor(second.width() // 2, second.height() // 2).name() == "#d52ace"
    assert path.read_bytes() == before


def test_detail_explains_missing_face_evidence_and_never_crops_duplicates(qtbot, tmp_path):
    from PySide6.QtWidgets import QLabel

    missing = _record(tmp_path, "missing")
    missing.decision.issues.add("EYES_CLOSED")
    missing.diagnostics.append("MODEL_UNAVAILABLE")
    duplicate = _record(tmp_path, "duplicate")
    duplicate.decision.issues.add("DUPLICATE")
    duplicate.face_regions = [(0.25, 0.25, 0.5, 0.5)]
    for record, issue in ((missing, "EYES_CLOSED"), (duplicate, "DUPLICATE")):
        dialog = PhotoDetailDialog([record], start_asset_id=record.asset.asset_id, focus_issue=issue)
        qtbot.addWidget(dialog)
        dialog.show()
        inset = dialog.findChild(QLabel, "face-evidence-preview")
        notice = dialog.findChild(QLabel, "face-evidence-notice")
        assert not dialog.rendered_face_rectangles
        assert inset is not None and not inset.isVisible()
        assert notice is not None
        assert notice.isVisible() == (issue == "EYES_CLOSED")
        if issue == "EYES_CLOSED":
            assert "tọa độ" in notice.text()
        else:
            assert "Trùng" in dialog.issues_label.text()
        dialog.close()


def test_eye_focus_crops_saved_upright_pixels_and_preserves_legacy_face_fallback(qtbot, tmp_path):
    from PIL import ImageDraw
    from otis_culling.storage.session_catalog import SessionCatalog

    path = tmp_path / "upright-eye-regions.png"
    image = Image.new("RGB", (256, 128), "#17aa32")
    draw = ImageDraw.Draw(image)
    draw.rectangle((32, 16, 95, 47), fill="#f22335")
    draw.rectangle((160, 16, 223, 47), fill="#235df2")
    stored_orientation = image.transpose(Image.Transpose.ROTATE_90)
    exif = Image.Exif()
    exif[274] = 6
    stored_orientation.save(path, exif=exif)
    original = path.read_bytes()
    rec = PhotoAnalysis(
        PhotoAsset("eyes", path, tmp_path, path.name),
        PhotoDecision("eyes", issues={"EYES_CLOSED", "DUPLICATE", "DARK_IMAGE", "BLUR", "HEAD_DOWN_EYE"}),
        face_regions=[(0.0, 0.0, 1.0, 1.0)],
        face_evidence={"face_observations": [{
            "validity": "VALID",
            "eye_regions": {"left": (0.125, 0.125, 0.25, 0.25), "right": (0.625, 0.125, 0.25, 0.25)},
        }]},
    )
    db = tmp_path / "app" / "runs.db"
    catalog = SessionCatalog(db)
    entry = catalog.record_run(tmp_path, None, source_mode="JPG_PLUS_RAW", records=[rec])
    catalog.close()
    catalog = SessionCatalog(db)
    restored = catalog.load_run(entry.run_id)[0]
    catalog.close()
    dialog = PhotoDetailDialog([restored], start_asset_id="eyes", focus_issue="EYES_CLOSED")
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.evidence_selector.count() == 2
    assert dialog.evidence_selector.currentText().startswith("Mắt trái")
    left = dialog.evidence_image.pixmap().toImage()
    assert left.width() == 2 * left.height()
    assert left.pixelColor(left.width() // 2, left.height() // 2).name() == "#f22335"
    dialog.evidence_selector.setFocus()
    qtbot.keyClick(dialog.evidence_selector, Qt.Key.Key_Down)
    assert dialog.evidence_selector.currentText().startswith("Mắt phải")
    right = dialog.evidence_image.pixmap().toImage()
    assert right.pixelColor(right.width() // 2, right.height() // 2).name() == "#235df2"
    dialog.close()

    for issue, shows_face in (("BLUR", True), ("HEAD_DOWN_EYE", True),
                              ("DUPLICATE", False), ("DARK_IMAGE", False)):
        focused = PhotoDetailDialog([restored], start_asset_id="eyes", focus_issue=issue)
        qtbot.addWidget(focused)
        focused.show()
        assert focused.evidence_image.isVisible() is shows_face
        if shows_face:
            assert "vùng mặt" in focused.evidence_image.accessibleName().lower()
            face = focused.evidence_image.pixmap().toImage()
            assert face.pixelColor(face.width() // 2, face.height() // 2).name() == "#17aa32"
        focused.close()

    restored.face_evidence["face_observations"][0]["eye_regions"] = {
        "left": ["stale", 0.125, 0.25, 0.25],
        "right": [-0.125, 0.125, 0.25, 0.25],
    }
    fallback = PhotoDetailDialog([restored], start_asset_id="eyes", focus_issue="EYES_CLOSED")
    qtbot.addWidget(fallback)
    fallback.show()
    assert fallback.evidence_selector.count() == 1
    assert "vùng mặt" in fallback.evidence_image.accessibleName().lower()
    face = fallback.evidence_image.pixmap().toImage()
    assert face.pixelColor(face.width() // 2, face.height() // 2).name() == "#17aa32"
    assert path.read_bytes() == original


def test_detail_fit_tracks_viewport_and_actual_size_uses_bounded_decoded_preview(qtbot, monkeypatch, tmp_path):
    path = tmp_path / "large.png"
    Image.new("RGB", (2400, 1200), "#708ca0").save(path)
    before = path.read_bytes()
    record = PhotoAnalysis(PhotoAsset("large", path, tmp_path, path.name), PhotoDecision("large"))
    dialog = PhotoDetailDialog([record], start_asset_id="large")
    qtbot.addWidget(dialog)
    dialog.resize(680, 520)
    dialog.show()
    qtbot.wait(25)

    def assert_fits():
        rendered = dialog.image_label.pixmap().size()
        viewport = dialog.scroll.viewport().size()
        assert rendered.width() <= viewport.width()
        assert rendered.height() <= viewport.height()
        assert abs(rendered.width() - 2 * rendered.height()) <= 1
        return rendered

    def forbid_reload(*args, **kwargs):
        raise AssertionError("Zoom should use the decoded preview in memory")

    smaller = assert_fits()
    monkeypatch.setattr(dialog.thumbnails, "get", forbid_reload)
    dialog.resize(1000, 720)
    qtbot.waitUntil(lambda: dialog.image_label.pixmap().width() > smaller.width())
    assert_fits()

    dialog.preview_size_button.click()
    pixmap = dialog.image_label.pixmap()
    assert (pixmap.width(), pixmap.height()) == (1600, 800)
    assert dialog.preview_size_button.text() == "100%"
    dialog.fit_button.click()
    assert_fits()
    assert path.read_bytes() == before
