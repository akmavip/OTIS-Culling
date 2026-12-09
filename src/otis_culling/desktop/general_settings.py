"""Export destination settings and saved gallery presentation preferences."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from PySide6.QtCore import QSettings, QSignalBlocker, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)


BACKGROUNDS = {'Checker', 'Dark', 'Light'}

STYLE = """
QDialog#otisGeneralSettings {background:#111114; color:#ebe9e3;}
QWidget {font-family:'Segoe UI'; font-size:13px;}
QLabel {color:#e8e7e2; background:transparent;}
QLabel#gsNotice {color:#e0bf88;}
QPushButton, QLineEdit {background:#252529; border:1px solid #49474a; border-radius:6px; padding:5px 9px; color:#eceae4;}
QPushButton:hover {background:#33302a; border-color:#a58b58;}
QPushButton#gsSave {background:#ddbc77; color:#201a11; border-color:#ddbc77; font-weight:600;}
QPushButton:focus, QLineEdit:focus {border:2px solid #dcb76a;}
"""


class GeneralSettingsDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.review = window
        self.store = QSettings(str(window.session_store.root / 'general-settings.ini'), QSettings.Format.IniFormat)
        self.view_buttons = dict(zip(('GRID', 'LARGE', 'LIST'),
                                     (window.view_grid_btn, window.view_large_btn, window.view_list_btn)))
        self.setObjectName('otisGeneralSettings')
        self.setWindowTitle('Cài đặt chung')
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setStyleSheet(STYLE)
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 15, 18, 15)
        layout.setSpacing(12)
        label = QLabel('Thư mục xuất ảnh')
        self.destination = QLineEdit()
        self.destination.setObjectName('gsDestinationRoot')
        self.destination.setAccessibleName(label.text())
        self.destination.setPlaceholderText('Cùng cấp với thư mục nguồn')
        self.destination.setReadOnly(True)
        label.setBuddy(self.destination)
        layout.addWidget(label)
        layout.addWidget(self.destination)
        self.auto_performance = QCheckBox('Tối ưu hiệu năng tự động')
        self.auto_performance.setObjectName('gsAutoPerformance')
        self.auto_performance.setStyleSheet('color:#e8e7e2;')
        self.auto_performance.setToolTip('Tự chọn số worker theo CPU, RAM và kích thước ảnh; áp dụng cho lần lọc mới R3.')
        layout.addWidget(self.auto_performance)
        row = QHBoxLayout()
        layout.addLayout(row)
        for caption, name, slot in (
            ('Chọn thư mục', 'gsChooseDestination', self.choose_destination),
            ('Về mặc định', 'gsResetDestination', lambda: self.set_destination(None)),
            ('Lưu', 'gsSave', self.save_destination),
            ('Hủy', 'gsCancel', self.reject),
        ):
            if name == 'gsSave':
                row.addStretch()
            button = QPushButton(caption)
            button.setObjectName(name)
            button.setAutoDefault(False)
            button.clicked.connect(slot)
            row.addWidget(button)
        self.notice = QLabel()
        self.notice.setObjectName('gsNotice')
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        self.notice.hide()
        layout.addWidget(self.notice)

        try:
            saved_scale = int(self.store.value('appearance/scale', 100))
        except (ValueError, TypeError, OverflowError):
            saved_scale = 100
        self.scale = saved_scale if 50 <= saved_scale <= 110 else 100
        self._restore_gallery()
        window.grid.displayModeChanged.connect(self._gallery_mode_changed)
        window.thumb_slider.valueChanged.connect(self._gallery_width_changed)
        window.thumb_slider.sliderReleased.connect(lambda: self._gallery_width_changed(window.thumb_slider.value()))

    def performance_auto(self):
        value=self.store.value("performance/auto",True)
        if type(value) is bool:
            return value
        return value!="false" if isinstance(value,str) and value in ("true","false") else True

    def show_settings(self):
        self.set_destination(self.review.session_store.load_settings().destination_root)
        self.auto_performance.setChecked(self.performance_auto())
        self.open()

    def set_destination(self, path):
        self.destination_root = path
        self.destination.setText(str(path) if path is not None else '')
        self.destination.setCursorPosition(0)
        self.notice.hide()

    def choose_destination(self):
        folder = QFileDialog.getExistingDirectory(
            self, 'Chọn thư mục xuất ảnh', str(self.destination_root or Path.home()))
        if folder:
            self.set_destination(Path(folder))

    def save_destination(self):
        try:
            self.review.save_destination_root(self.destination_root)
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.notice.setText(str(exc))
            self.notice.show()
            return
        previous=self.performance_auto()
        requested=self.auto_performance.isChecked()
        if requested!=previous and not self._store({'performance/auto':requested}):
            # Export destination is already saved by its own transaction.
            # Do not report success for the preference when its write failed.
            self.store.setValue('performance/auto',previous)
            self.store.sync()
            self.notice.setText('Đã lưu thư mục xuất ảnh, nhưng không thể lưu tùy chọn hiệu năng.')
            self.notice.show()
            return
        self.accept()

    def _store(self, values):
        for key, value in values.items():
            self.store.setValue(key, value)
        self.store.sync()
        if self.store.status() == QSettings.Status.NoError:
            return True
        self.notice.setText('Không thể lưu cài đặt. Hãy kiểm tra quyền ghi thư mục dữ liệu.')
        self.notice.show()
        if not self.isVisible():
            self.review.statusBar().showMessage(self.notice.text(), 8000)
        return False

    def preview_background(self):
        key = self.store.value('appearance/background', 'Checker')
        return key if isinstance(key, str) and key in BACKGROUNDS else 'Checker'

    def apply_preview_background(self, dialog):
        background = self.preview_background()
        apply_preview_surface(dialog.scroll.viewport(), dialog.image_label, background)
        apply_preview_surface(dialog.peer_scroll.viewport(), dialog.peer_image, background)

    def apply_scale(self):
        factor = self.scale / 100
        for root in (self.review.centralWidget(), self):
            for widget in [root, *root.findChildren(QWidget)]:
                current = widget.styleSheet()
                if not current:
                    continue
                original = widget.property('otisUnscaledStyle')
                if original is None or widget.property('otisScaledStyle') != current:
                    original = current
                    widget.setProperty('otisUnscaledStyle', original)
                updated = _scaled_style(original, factor) if factor != 1 else original
                widget.setProperty('otisScaledStyle', updated)
                if updated != current:
                    widget.setStyleSheet(updated)

    def _restore_gallery(self):
        mode = self.store.value('gallery/view', self.review.grid.display_mode)
        if not isinstance(mode, str) or mode not in self.view_buttons:
            mode = 'GRID'
        if self.review.grid.display_mode != mode:
            self.view_buttons[mode].click()
        self._restore_width(mode)

    def _restore_width(self, mode):
        if mode != 'GRID':
            return
        from .thumb_steps import snap_thumbnail_width
        slider = self.review.thumb_slider
        current = self.review.grid.card_delegate.card_width
        # v11.18 PD-04: saved/default widths land on the nearest zoom step.
        width = snap_thumbnail_width(self.store.value('gallery/width-' + mode, current))
        with QSignalBlocker(slider):
            slider.setValue(width)
        if width != current:
            self.review.grid.set_thumbnail_size(width)

    def _gallery_mode_changed(self, mode):
        self._restore_width(mode)
        self._store({'gallery/view': mode})

    def _gallery_width_changed(self, _width=None):
        from .thumb_steps import snap_thumbnail_width
        mode = self.review.grid.display_mode
        if mode == 'GRID' and not self.review.thumb_slider.isSliderDown():
            # The slider snaps re-entrantly; store the settled step, not the raw drag value.
            self._store({'gallery/width-' + mode: snap_thumbnail_width(self.review.thumb_slider.value())})


# Scale only native text and control padding. Pixel geometry of photo canvases,
# thumbnail cells and face evidence remains tied to image coordinates.
_TEXT_METRICS = re.compile(r'(?<![\w-])(font-size|font|padding(?:-(?:top|right|bottom|left))?)(\s*:\s*)([^;}]+)')
_CSS_LENGTH = re.compile(r'(-?\d+(?:\.\d+)?)(px|pt)')


def _scaled_style(style, factor):
    def scale_declaration(match):
        def scale_length(length):
            return f'{round(float(length[1]) * factor)}{length[2]}'
        return match[1] + match[2] + _CSS_LENGTH.sub(scale_length, match[3])
    return _TEXT_METRICS.sub(scale_declaration, style)


def apply_preview_surface(viewport, image_label, background):
    if background == 'Checker':
        tile = QPixmap(24, 24)
        tile.fill(QColor('#323236'))
        painter = QPainter(tile)
        painter.fillRect(0, 0, 12, 12, QColor('#404045'))
        painter.fillRect(12, 12, 12, 12, QColor('#404045'))
        painter.end()
        brush = QBrush(tile)
    else:
        brush = QBrush(QColor('#eeece8' if background == 'Light' else '#101015'))
    palette = viewport.palette()
    for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base):
        palette.setBrush(role, brush)
    viewport.setPalette(palette)
    viewport.setAutoFillBackground(True)
    text = '#202024' if background == 'Light' else '#f2f0eb'
    image_label.setStyleSheet(f'background:transparent; color:{text};')


def install_general_settings(window, global_header_layout):
    """Attach after the review gallery, view controls and global header exist."""
    dialog = GeneralSettingsDialog(window)
    window.general_settings_dialog = dialog
    from .otis_shell import action
    button = action('Cài đặt chung', dialog.show_settings, glyph='gear')
    button.setObjectName('generalSettingsButton')
    global_header_layout.addWidget(button)
    window.general_settings_button = button
    if dialog.scale != 100:
        dialog.apply_scale()
    viewer = getattr(window, 'large_review', None)
    if viewer is not None:
        viewer.set_preview_background(dialog.preview_background())
    return dialog
