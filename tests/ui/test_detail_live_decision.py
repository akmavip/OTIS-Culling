from copy import deepcopy

from PIL import Image
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.culling.groups import DuplicateService
from otis_culling.desktop.detail_dialog import PhotoDetailDialog
from otis_culling.desktop.scene_review import SceneReviewDialog
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints


def album(qtbot, tmp_path):
    root = tmp_path / "album"
    root.mkdir()
    records = []
    for key in ("a", "b"):
        path = root / (key + ".jpg")
        Image.new("RGB", (920, 970), (45, 60, 80)).save(path)
        asset = PhotoAsset(key, path, root, path.name)
        records.append(PhotoAnalysis(asset, PhotoDecision(key), sharpness=100 if key == "b" else 50,
                                     phash=bytes(32), color_signature=(0., 0., 0.),
                                     source_fingerprints=capture_source_fingerprints((path,))))
    window = MainWindow(data_dir=tmp_path / "state", workflow_version=3)
    qtbot.addWidget(window)
    window.source_folder = root
    window.model.replace(records)
    window.show()
    return window, records


def open_and_exercise(window, action):
    errors = []

    def interact():
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, PhotoDetailDialog)
            action(dialog)
        except BaseException as exc:
            errors.append(exc)
        finally:
            dialog.reject()

    QTimer.singleShot(0, interact)
    window.open_photo("a")
    if errors:
        raise errors[0]


def test_live_and_final_replacements_preserve_pressed_decision_and_photo_view(qtbot, tmp_path):
    window, records = album(qtbot, tmp_path)
    window._live_run_id = "test-live"
    window.live_lanes.start("test-live", window._live_generation)
    window.set_filter("KEEP")

    def exercise(detail):
        qtbot.waitUntil(lambda: detail.preview_size_button.isEnabled())
        detail.preview_size_button.click()
        detail.zoom_in_button.click()
        hbar, vbar = detail.scroll.horizontalScrollBar(), detail.scroll.verticalScrollBar()
        hbar.setValue(24)
        vbar.setValue(51)
        position = hbar.value(), vbar.value()
        assert position[1] > 0
        generation = detail._frame_generation
        assert detail.reject_button.text() == "Bỏ" and detail.reject_button.accessibleName() == "Bỏ a.jpg"

        # The result changes between a real mouse down and its matching release.
        qtbot.mousePress(detail.reject_button, Qt.MouseButton.LeftButton)
        grouped = deepcopy(records)
        DuplicateService().apply_groups(grouped, window.settings)
        assert not grouped[0].decision.is_kept and grouped[1].decision.is_kept
        window._analysis_live_groups(grouped)
        assert detail.keep_button.text() == "Giữ ảnh bên trái" and detail.decision_target.text() == "a.jpg"
        assert "b.jpg" in detail.main_caption.text() and detail.relation_button.text() == "Xem nhóm trùng"
        assert not window.model.visible_index("a").isValid() and not window.model.context_ids

        # A further comparison-row upsert and differently ordered final reset
        # must refresh this same asset and all already-open navigation records.
        final = deepcopy(grouped[::-1])
        final[1].asset.width = 920
        window.model.upsert(final[1])
        assert detail.records[detail.index] is final[1]
        window._analysis_done(final)
        assert window.analysis_finished and window._active_catalog_run_id
        assert detail.active_asset_id == "a"
        assert [r.asset.asset_id for r in detail.records] == ["b", "a"]
        assert all(window.model.find(r.asset.asset_id) is r for r in detail.records)
        assert generation == detail._frame_generation and detail._verified_worker is None
        assert detail.current_zoom == 1.25 and (hbar.value(), vbar.value()) == position

        qtbot.mouseRelease(detail.reject_button, Qt.MouseButton.LeftButton)
        by_id = {r.asset.asset_id: r for r in window.session_catalog.load_run(window._active_catalog_run_id)}
        assert by_id["a"].decision.override is False and by_id["b"].decision.override is None
        assert detail.keep_button.text() == "Giữ ảnh bên trái" and detail.decision_target.text() == "a.jpg"
        assert window.undo_review() == 1
        assert window.model.find("a").decision.override is None

        # A deliberate fresh click on the separate green action creates a keep lock.
        detail.keep_button.click()
        by_id = {r.asset.asset_id: r for r in window.session_catalog.load_run(window._active_catalog_run_id)}
        assert by_id["a"].decision.override is True and by_id["b"].decision.override is None
        assert detail.reject_button.text() == "Bỏ ảnh bên trái" and detail.reject_button.accessibleName().endswith("a.jpg")
        assert generation == detail._frame_generation

    open_and_exercise(window, exercise)


def test_nested_detail_opens_actual_scene_for_its_current_asset(qtbot, tmp_path):
    window, records = album(qtbot, tmp_path)
    DuplicateService().apply_groups(records, window.settings)
    window.model.replace(records)
    parent_dialog = QDialog(window)
    qtbot.addWidget(parent_dialog)
    parent_dialog.open()
    qtbot.waitUntil(lambda: QApplication.activeModalWidget() is parent_dialog)

    def exercise(detail):
        assert detail.parentWidget() is parent_dialog
        assert detail.relation_button.isVisible()
        inspected = []

        def inspect_scene():
            scene = QApplication.activeModalWidget()
            if isinstance(scene, SceneReviewDialog):
                inspected.append((scene.current_id(), scene.partner.currentData()))
                scene.reject()

        QTimer.singleShot(0, inspect_scene)
        detail.relation_button.click()
        assert inspected == [("a", "b")]
        assert QApplication.activeModalWidget() is detail and detail.active_asset_id == "a"

    open_and_exercise(window, exercise)
    assert QApplication.activeModalWidget() is parent_dialog
