"""General preferences use the active data directory and the real review controls."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QDesktopServices, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import QLineEdit, QPushButton, QSlider

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.detail_dialog import PhotoDetailDialog
from otis_culling.engine import PhotoAnalysis


def window_at(qtbot, directory):
    window = MainWindow(data_dir=directory)
    qtbot.addWidget(window)
    window.show()
    return window


def settings(window, qtbot):
    window.general_settings_button.click()
    dialog = window.general_settings_dialog
    qtbot.waitUntil(dialog.isVisible)
    return dialog


def control(dialog, name, widget_type=QPushButton):
    widget = dialog.findChild(widget_type, name)
    assert widget is not None, name
    return widget


def tab(dialog, name):
    dialog.navigation.setCurrentRow(dialog.tab_ids.index(name))


def test_settings_isolate_shortcuts_and_preserve_review(qtbot, tmp_path):
    window = window_at(qtbot, tmp_path)
    asset = PhotoAsset('a', tmp_path / 'one.jpg', tmp_path, 'one.jpg')
    record = PhotoAnalysis(asset, PhotoDecision('a', auto_keep=True), status='OK')
    window.model.replace([record])
    window.set_filter('KEEP')
    window.grid.setCurrentIndex(window.model.index(0, 0))
    calls = []
    for shortcut in window.findChildren(QShortcut):
        if shortcut.key().matches(QKeySequence(QKeySequence.StandardKey.Undo)) == QKeySequence.SequenceMatch.ExactMatch:
            shortcut.activated.connect(lambda: calls.append('undo'))
    dialog = settings(window, qtbot)
    assert dialog.navigation.count() == 6
    assert dialog.navigation.currentItem().text() == 'API / Kết nối'
    qtbot.keyClick(dialog.navigation, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert calls == []
    control(dialog, 'gsBack').click()
    assert not dialog.isVisible()
    assert window.grid.currentIndex().data() == 'one.jpg'
    assert window.model.active_filter == 'KEEP'
    assert record.decision.override is None


def test_real_appearance_settings_round_trip_and_isolation(qtbot, tmp_path):
    path = tmp_path / 'profile'
    window = window_at(qtbot, path)
    dialog = settings(window, qtbot)
    tab(dialog, 'appearance')
    control(dialog, 'gsViewLARGE').click()
    assert window.grid.display_mode == 'LARGE'
    assert not control(dialog, 'gsSizeLarge').isEnabled()
    control(dialog, 'gsViewLIST').click()
    assert window.grid.display_mode == 'LIST'
    assert not control(dialog, 'gsSizeLarge').isEnabled()
    control(dialog, 'gsViewGRID').click()
    control(dialog, 'gsSizeMedium').click()
    assert window.grid.card_delegate.card_width == 250
    control(dialog, 'gsBackgroundLight').click()
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    window.thumb_slider.setValue(277)
    window.view_large_btn.click()
    assert window.grid.display_mode == 'LARGE'
    window.view_grid_btn.click()
    assert window.thumb_slider.value() == window.grid.card_delegate.card_width == 277
    window.view_list_btn.click()
    window.close()

    restored = window_at(qtbot, path)
    assert restored.grid.display_mode == 'LIST'
    restored.view_grid_btn.click()
    assert restored.grid.card_delegate.card_width == restored.thumb_slider.value() == 277
    restored_dialog = settings(restored, qtbot)
    assert restored_dialog.navigation.currentItem().text() == 'Giao diện'
    assert control(restored_dialog, 'gsBackgroundLight').isChecked()
    restored.close()
    other = window_at(qtbot, tmp_path / 'other')
    assert other.grid.display_mode == 'GRID'
    assert other.thumb_slider.value() == 194
    assert settings(other, qtbot).navigation.currentItem().text() == 'API / Kết nối'


def test_studio_requires_explicit_valid_save(qtbot, tmp_path):
    window = window_at(qtbot, tmp_path)
    dialog = settings(window, qtbot)
    tab(dialog, 'account')
    name = control(dialog, 'gsStudioName', QLineEdit)
    email = control(dialog, 'gsStudioEmail', QLineEdit)
    name.setText('  Ánh Sáng  ')
    email.setText('missing-at')
    control(dialog, 'gsSaveStudio').click()
    assert 'email' in dialog.studio_status.text().lower()
    email.setText('anh@example.org')
    control(dialog, 'gsSaveStudio').click()
    assert 'Đã lưu' in dialog.studio_status.text()
    name.setText('Bản chưa lưu')
    control(dialog, 'gsBack').click()
    dialog = settings(window, qtbot)
    assert control(dialog, 'gsStudioName', QLineEdit).text() == 'Ánh Sáng'
    window.close()
    restored = settings(window_at(qtbot, tmp_path), qtbot)
    assert control(restored, 'gsStudioName', QLineEdit).text() == 'Ánh Sáng'
    assert control(restored, 'gsStudioEmail', QLineEdit).text() == 'anh@example.org'


def test_absent_integrations_explain_controls_and_enable_api_navigation(qtbot, tmp_path):
    window = window_at(qtbot, tmp_path)
    dialog = settings(window, qtbot)
    for page, name, keyword in (
        ('api', 'gsCalendar', 'Calendar'), ('api', 'gsPasteKey', 'Gemini'),
        ('album', 'gsExportFolder', 'album'), ('advanced', 'gsOrphans', 'album'),
    ):
        tab(dialog, page)
        widget = control(dialog, name)
        assert not widget.isEnabled()
        assert keyword in widget.toolTip()
    tab(dialog, 'advanced')
    control(dialog, 'gsOpenApi').click()
    assert dialog.navigation.currentItem().text() == 'API / Kết nối'
    assert not control(dialog, 'gsApiKey', QLineEdit).isEnabled()


def test_preview_background_reaches_open_photo(qtbot, tmp_path, monkeypatch):
    window = window_at(qtbot, tmp_path)
    dialog = settings(window, qtbot)
    tab(dialog, 'appearance')
    control(dialog, 'gsBackgroundLight').click()
    control(dialog, 'gsBack').click()
    asset = PhotoAsset('a', tmp_path / 'unavailable.jpg', tmp_path, 'unavailable.jpg')
    window.model.replace([PhotoAnalysis(asset, PhotoDecision('a', auto_keep=True), status='PENDING')])
    brushes = []

    def inspect(viewer):
        brushes.append(viewer.scroll.viewport().palette().brush(QPalette.ColorRole.Window).color().lightness())
        return 0

    monkeypatch.setattr(PhotoDetailDialog, 'exec', inspect)
    window.open_photo('a')
    assert len(brushes) == 1 and brushes[0] > 200


def test_api_link_opens_only_on_explicit_click(qtbot, tmp_path, monkeypatch):
    opened = []
    def open_url(url):
        opened.append(url.toString())
        return True
    monkeypatch.setattr(QDesktopServices, 'openUrl', open_url)
    window = window_at(qtbot, tmp_path)
    dialog = settings(window, qtbot)
    assert opened == []
    control(dialog, 'gsGetKey').click()
    assert opened == ['https://aistudio.google.com/apikey']
    assert not control(dialog, 'gsApiKey', QLineEdit).isEnabled()


def test_scale_affects_native_text_resets_and_restores(qtbot, tmp_path):
    window = window_at(qtbot, tmp_path)
    window.resize(1024, 768)
    dialog = settings(window, qtbot)
    tab(dialog, 'appearance')
    scale = control(dialog, 'gsScale', QSlider)
    base_button = window.view_grid_btn.font().pixelSize()
    base_nav = dialog.navigation.font().pixelSize()
    assert base_button > 0 and base_nav > 0
    scale.setValue(80)
    assert window.view_grid_btn.font().pixelSize() < base_button
    assert dialog.navigation.font().pixelSize() < base_nav
    control(dialog, 'gsDefaultScale').click()
    assert scale.value() == 100
    assert window.view_grid_btn.font().pixelSize() == base_button
    scale.setValue(110)
    assert window.view_grid_btn.font().pixelSize() > base_button
    assert dialog.minimumSizeHint().width() <= 1024
    control(dialog, 'gsBack').click()
    window.close()
    restored = window_at(qtbot, tmp_path)
    assert restored.view_grid_btn.font().pixelSize() > base_button
    assert control(settings(restored, qtbot), 'gsScale', QSlider).value() == 110
