"""Photographer-facing controls for local, validated v3 suggestions."""
from __future__ import annotations

from collections import defaultdict
import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QPushButton, QTabWidget, QVBoxLayout, QWidget)

from ..learning.studio import GENRES, REASONS, scene_id
from ..learning.studio_model import MIN_PER_CLASS, MIN_SHOOTS, MIN_VOTES


def _label(text=""):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def _name(photo):
    return f"{photo['primary']['role']} · {photo['primary']['relative']}"


def summary(report, pairs=False):
    metric = "cặp" if pairs else "ảnh có cảnh báo"
    text = f"{report.count}/{MIN_VOTES} {metric} · {report.shoots}/{MIN_SHOOTS} buổi độc lập"
    if not pairs:
        text += f" · Giữ {report.positive}/{MIN_PER_CLASS} · Bỏ {report.count - report.positive}/{MIN_PER_CLASS}"
    if report.gain is not None:
        text += f" · So với máy trên buổi giữ riêng {report.gain * 100:+.1f} điểm phần trăm."
    if report.active:
        return text + " Đang áp dụng gu."
    return text + " Chưa mở gợi ý cá nhân."


class StudioPanel(QWidget):
    def __init__(self, catalog, run_id, parent):
        super().__init__(parent)
        self.service = catalog.preferences.studio
        self.run_id = run_id
        self.settings = self.service.settings(run_id)
        self.catalog = catalog
        # The history viewer can inspect any run, but only the active editor
        # owns its revision-checked review command and undo history.
        self.editor = parent
        while self.editor is not None and not hasattr(self.editor, "set_manual_choice"):
            self.editor = self.editor.parentWidget()
        self.entry = catalog._entry(run_id)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.note = _label()
        layout.addWidget(self.note)
        row = QHBoxLayout()
        row.addWidget(QLabel("Buổi chụp"))
        self.shoot = QLineEdit(self.service.shoot(run_id))
        self.shoot.setMaxLength(120)
        self.shoot.setPlaceholderText("Dùng cùng tên cho các thư mục của một buổi")
        row.addWidget(self.shoot, 1)
        save = QPushButton("Lưu tên buổi")
        save.clicked.connect(self.save_shoot)
        row.addWidget(save)
        layout.addLayout(row)
        tabs = QTabWidget()
        layout.addWidget(tabs, 1)
        main = QWidget()
        body = QVBoxLayout(main)
        self.rescue_progress = _label()
        body.addWidget(self.rescue_progress)
        self.rescues = QListWidget()
        self.rescues.setAccessibleName("Ảnh được gợi ý có thể giữ")
        body.addWidget(self.rescues, 1)
        actions = QHBoxLayout()
        for title, value in (("Xem ảnh", None), ("Xác nhận Giữ", True), ("Xác nhận Bỏ", False)):
            button = QPushButton(title)
            button.clicked.connect(lambda checked=False, choice=value: self.review(choice))
            actions.addWidget(button)
            button.setEnabled(self.editor is not None and self.editor._active_catalog_run_id == run_id)
        body.addLayout(actions)
        tabs.addTab(main, "Có thể giữ")
        pair = QWidget()
        body = QVBoxLayout(pair)
        self.scene = QComboBox()
        self.scene.setAccessibleName("Cảnh để so cặp")
        self.genre = QComboBox()
        self.genre.setAccessibleName("Thể loại của cảnh")
        for key, title in GENRES.items():
            self.genre.addItem(title, key)
        head = QHBoxLayout()
        head.addWidget(self.scene, 2)
        head.addWidget(self.genre, 1)
        body.addLayout(head)
        self.pair_progress = _label()
        body.addWidget(self.pair_progress)
        self.ranking = QListWidget()
        self.ranking.setMaximumHeight(120)
        self.ranking.setAccessibleName("Thứ tự ảnh đề xuất trong cảnh")
        body.addWidget(self.ranking)
        self.selectors, self.images = [], []
        choices = QHBoxLayout()
        for side in (0, 1):
            column = QVBoxLayout()
            selector = QComboBox()
            selector.setAccessibleName("Ảnh bên " + ("trái", "phải")[side])
            selector.currentIndexChanged.connect(self.previews)
            self.selectors.append(selector)
            column.addWidget(selector)
            image = _label()
            image.setAlignment(Qt.AlignmentFlag.AlignCenter)
            image.setMinimumHeight(100)
            self.images.append(image)
            column.addWidget(image, 1)
            pick = QPushButton("Ưa ảnh " + ("trái", "phải")[side])
            pick.clicked.connect(lambda checked=False, index=side: self.choose(index))
            column.addWidget(pick)
            choices.addLayout(column, 1)
        body.addLayout(choices, 1)
        bottom = QHBoxLayout()
        self.reason = QComboBox()
        self.reason.setAccessibleName("Lý do chọn ảnh")
        for key,title in REASONS.items():
            self.reason.addItem(title, key)
        bottom.addWidget(self.reason)
        undo = QPushButton("Hoàn tác chọn cặp")
        undo.clicked.connect(self.undo)
        bottom.addWidget(undo)
        body.addLayout(bottom)
        tabs.addTab(pair, "So cặp và xếp hạng")
        from .pitch_corrections import PitchCorrections
        self.pitch = PitchCorrections(self.service, run_id)
        tabs.addTab(self.pitch, "Sửa nhãn mắt")
        self.scene.currentIndexChanged.connect(self.show_scene)
        self.genre.activated.connect(self.change_genre)
        self.previews_cache = {}
        self.feedback = _label()
        layout.addWidget(self.feedback)
        self.refresh()
        self.setEnabled(self.service.enabled(self.settings))

    def refresh(self):
        self.photos = self.service.photos(self.run_id)
        enabled = self.service.enabled(self.settings)
        self.pitch.refresh(self.photos, enabled and self.settings.get("eye_sensitivity", 67) > 0)
        self.note.setText("Gợi ý dùng các lựa chọn trên máy này. Đặt tên buổi để đưa ảnh vào kiểm định."
                          if enabled else "Học gu đã tắt trong cài đặt phiên.")
        report = self.service.evaluate() if enabled else None
        self.rescue_progress.setText(summary(report) if report else "")
        rescue = self.service.rescue(self.photos, self.settings, report) if report else []
        self.rescue_rows = [p for p,_,_ in rescue]
        self.rescues.clear()
        for photo, score, why in rescue:
            explanation = ", ".join(why) if why else "Tỷ lệ giữ đã học"
            self.rescues.addItem(f"Có thể giữ · {_name(photo)} · {score:.0%} · {explanation}")
        self.rescues.setCurrentRow(0)
        self.scenes = defaultdict(list)
        for photo in self.photos:
            if photo["status"] == "OK" and (scene := scene_id(photo)):
                self.scenes[scene].append(photo)
        selected = self.scene.currentData()
        self.scene.blockSignals(True)
        self.scene.clear()
        for scene, photos in self.scenes.items():
            if len(photos) >= 2:
                self.scene.addItem(f"{_name(photos[0])} · {len(photos)} ảnh", scene)
        self.scene.setCurrentIndex(max(0, self.scene.findData(selected)))
        self.scene.blockSignals(False)
        self.show_scene()

    def show_scene(self, *_):
        scene = self.scene.currentData()
        self.genre.setCurrentIndex(self.genre.findData(self.service.genre(self.run_id, scene)))
        self.ranking.clear()
        self.current = {}
        self.pair_progress.clear()
        if scene and self.service.enabled(self.settings):
            report = self.service.evaluate(self.genre.currentData())
            self.pair_progress.setText(summary(report, pairs=True))
            ordered = self.service.rank_scene(self.scenes[scene], self.settings, report)
            self.current = {p["asset_id"]: p for p in ordered}
            for rank, photo in enumerate(ordered, 1):
                self.ranking.addItem(f"{rank} · {_name(photo)}")
        else:
            self.pair_progress.setText("Cần một cảnh có ít nhất hai ảnh đã phân tích.")
        for side, selector in enumerate(self.selectors):
            previous = selector.currentData()
            selector.blockSignals(True)
            selector.clear()
            for key, photo in self.current.items():
                selector.addItem(_name(photo), key)
            old = selector.findData(previous)
            selector.setCurrentIndex(old if old >= 0 else side)
            selector.blockSignals(False)
        self.previews()

    def previews(self, *_):
        from ..analysis import load_rgb
        from ..engine import _make_thumbnail
        for selector, label in zip(self.selectors, self.images):
            key = selector.currentData()
            if not key:
                label.clear()
                continue
            if key not in self.previews_cache:
                pix = QPixmap()
                rec = self.editor.model.find(key) if self.editor and self.editor._active_catalog_run_id == self.run_id else None
                photo = self.current[key]
                if rec and rec.thumbnail_png:
                    pix.loadFromData(rec.thumbnail_png)
                if pix.isNull():
                    root = self.entry.raw_root if photo["primary"]["role"] == "RAW" else self.entry.source_root
                    try:
                        if root:
                            pix.loadFromData(_make_thumbnail(load_rgb(root / photo["primary"]["relative"], 420)))
                    except (OSError, RuntimeError, ValueError):
                        pass
                if len(self.previews_cache) >= 16:
                    self.previews_cache.pop(next(iter(self.previews_cache)))
                self.previews_cache[key] = pix
            pix = self.previews_cache[key]
            if pix.isNull():
                label.setText("Chưa mở được ảnh nguồn.")
            else:
                label.setPixmap(pix.scaled(265, 160, Qt.AspectRatioMode.KeepAspectRatio,
                                           Qt.TransformationMode.SmoothTransformation))

    def _change(self, operation, success):
        try:
            operation()
            self.refresh()
        except (sqlite3.Error, ValueError, OSError) as exc:
            self.feedback.setText(str(exc))
        else:
            self.feedback.setText(success)

    def save_shoot(self):
        self._change(lambda: self.service.name_shoot(self.run_id, self.shoot.text()), "Đã ghi tên buổi chụp.")

    def change_genre(self, *_):
        self._change(lambda: self.service.set_genre(self.run_id, self.scene.currentData(), self.genre.currentData()),
                     "Đã ghi thể loại cho cảnh.")

    def choose(self, side):
        winner, other = self.selectors[side].currentData(), self.selectors[1 - side].currentData()
        self._change(lambda: self.service.choose_pair(self.run_id, self.scene.currentData(),
                                                      winner, other, self.reason.currentData()),
                     "Đã ghi lựa chọn cho cặp ảnh.")

    def undo(self):
        def undo():
            if not self.service.undo_pair(self.run_id, self.scene.currentData()):
                raise ValueError("Cảnh này chưa có lựa chọn cặp để hoàn tác.")
        self._change(undo, "Đã hoàn tác lựa chọn cặp gần nhất của cảnh.")

    def review(self, value):
        row = self.rescues.currentRow()
        if row < 0 or not self.editor or self.editor._active_catalog_run_id != self.run_id:
            return
        key = self.rescue_rows[row]["asset_id"]
        if value is None:
            self.editor.open_photo(key)
        elif self.editor.set_manual_choice(key, value):
            self.refresh()


def install_studio_action(window):
    menu = window.settings_button.menu()
    def prepare():
        if getattr(window.settings, "workflow_version", 2) >= 3 and not hasattr(window, "studio_preferences_action"):
            action = menu.addAction("Gu của studio…")
            action.triggered.connect(open_dialog)
            window.studio_preferences_action = action
        action = getattr(window, "studio_preferences_action", None)
        if action:
            action.setVisible(getattr(window.settings, "workflow_version", 2) >= 3)
            action.setEnabled(bool(window._active_catalog_run_id and window.analysis_finished))
    def open_dialog():
        if window._active_catalog_run_id and window.analysis_finished:
            from .preferences_dialog import PreferencesDialog
            PreferencesDialog(window.session_catalog, window._active_catalog_run_id, window).exec()
    menu.aboutToShow.connect(prepare)
