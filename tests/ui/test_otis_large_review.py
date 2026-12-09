from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtGui import QDesktopServices

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis


def thumbnail(size=(12, 18)):
    image = Image.new("RGB", size, "#c53b55")
    with BytesIO() as out:
        image.save(out, format="PNG")
        return out.getvalue()


def record(root, asset_id, keep=True, status="OK"):
    path = root / (asset_id + ".jpg")
    asset = PhotoAsset(asset_id, path, root, path.name, width=1200, height=1800)
    decision = PhotoDecision(asset_id, auto_keep=keep)
    return PhotoAnalysis(asset, decision, status=status, thumbnail_png=thumbnail())


@pytest.fixture
def window(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "store")
    qtbot.addWidget(window)
    window.show()
    window.model.replace([record(tmp_path, "a"), record(tmp_path, "b", False),
                          record(tmp_path, "c")])
    return window


def test_opens_inline_at_current_image_and_shares_grid_selection(window, qtbot):
    model, grid = window.model, window.grid
    selection = grid.selectionModel()
    selection.select(model.index(0, 0), QItemSelectionModel.SelectionFlag.Select)
    selection.setCurrentIndex(model.index(1, 0), QItemSelectionModel.SelectionFlag.NoUpdate)
    window.view_large_btn.click()
    page = window.large_review
    assert page.isVisible() and not grid.isVisible()
    assert page.filename.text() == "b.jpg"
    assert page.position.text() == "2 / 3"
    assert page.decision.text() == "Bỏ"
    assert page.dimensions.text() == "1200 × 1800"
    assert page.orientation.text() == "Dọc"
    assert page.preview.image.size().width() == 12

    page.select_button.click()
    assert page.select_button.text() == "Bỏ chọn ảnh"
    assert set(i.row() for i in grid.selectedIndexes()) == {0, 1}
    qtbot.keyClick(page, Qt.Key.Key_Right)
    assert page.active_asset_id == "c"
    assert page.select_button.text() == "Chọn ảnh này"
    page.next_button.click()
    assert page.position.text() == "1 / 3"
    page.previous_button.click()
    window.view_list_btn.click()
    assert grid.isVisible() and not page.isVisible()
    assert model.get(grid.currentIndex()).asset.asset_id == "c"
    assert set(i.row() for i in grid.selectedIndexes()) == {0, 1}


def test_preserves_asset_on_refilter_and_uses_review_history(window):
    page, model = window.large_review, window.model
    window.grid.set_display_mode("LARGE")
    page.previous_button.click()
    assert page.active_asset_id == "c"
    window.set_filter("KEEP")
    assert (page.active_asset_id, page.position.text()) == ("c", "2 / 2")
    page.reject_button.click()
    assert model.find("c").decision.override is False
    assert (page.active_asset_id, page.position.text()) == ("a", "1 / 1")
    assert not page.next_button.isEnabled()
    assert window.undo_review() == 1
    assert model.find("c").decision.override is None
    assert page.position.text() == "1 / 2"

    window.set_filter("REJECT")
    assert page.active_asset_id == "b"
    page.keep_button.click()
    assert model.find("b").decision.override is True
    assert not page.isVisible()
    window.set_filter("ALL")
    assert (page.active_asset_id, page.position.text()) == ("b", "2 / 3")
    page.keep_button.click()  # Repeating an explicit choice keeps undo at the original edit.
    assert window.undo_review() == 1
    assert model.find("b").decision.override is None


def test_live_replacements_stale_and_unavailable_frames(window, tmp_path):
    page, model = window.large_review, window.model
    window.grid.set_display_mode("LARGE")
    replacement = record(tmp_path, "a")
    replacement.thumbnail_png = thumbnail((21, 13))
    model.upsert(replacement)
    assert page.preview.image.width() == 21
    replacement.diagnostics.append("METRICS_CACHE_STALE_REANALYZE")
    model.upsert(replacement)
    assert page.preview.image.isNull()
    assert "phân tích lại" in page.preview.text()
    replacement.diagnostics.clear()
    replacement.thumbnail_png = thumbnail((1700, 1))
    model.upsert(replacement)
    assert page.preview.image.isNull()

    replacement = record(tmp_path, "raw", status="UNSUPPORTED")
    replacement.thumbnail_png = b""
    model.replace([replacement])
    assert page.filename.text() == "raw.jpg"
    assert not page.keep_button.isEnabled() and not page.reject_button.isEnabled()
    assert page.preview.text() == "RAW không hỗ trợ"
    window._history_active = True
    replacement.status = "OK"
    model.upsert(replacement)
    assert "xác minh" in page.preview.text()
    model.replace([])
    assert page.active_asset_id is None


def test_detail_and_containing_folder_use_current_photo(window, tmp_path, monkeypatch):
    opened, folders = [], []
    monkeypatch.setattr(window, "open_photo", lambda asset_id, **opts: opened.append((asset_id, opts)))
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: folders.append(url.toLocalFile()) or True)
    window.view_large_btn.click()
    page = window.large_review
    page.next_button.click()
    page.detail_button.click()
    page.folder_button.click()
    assert opened == [("b", {"show_details": True})]
    assert [Path(folder) for folder in folders] == [tmp_path]


def test_exit_large_returns_to_previous_list(window, qtbot):
    window.grid.set_display_mode("LIST")
    window.grid.set_display_mode("LARGE")
    assert window.large_review.exit_button.accessibleName() == "Đóng ảnh"
    window.large_review.exit_button.click()
    assert window.grid.display_mode == "LIST"
