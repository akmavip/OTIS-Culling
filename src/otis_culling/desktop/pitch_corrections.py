"""Review saved eye crops and explicitly label downward head pitch."""
import base64
import binascii
import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..learning.pitch import MIN_CORRECTIONS, measured_pitch


class PitchCorrections(QWidget):
    def __init__(self, service, run_id):
        super().__init__()
        self.service, self.run_id = service, run_id
        self.rows = {}
        layout = QVBoxLayout(self)
        self.progress = QLabel()
        self.progress.setWordWrap(True)
        layout.addWidget(self.progress)
        self.selector = QComboBox()
        self.selector.setAccessibleName("Ảnh và khuôn mặt để sửa nhãn góc cúi")
        layout.addWidget(self.selector)
        self.crop = QLabel()
        self.crop.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.crop, 1)
        self.info = QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        bar = QHBoxLayout()
        self.buttons = []
        for text, label in (("Nhìn xuống do cúi đầu", True), ("Không do cúi đầu", False), ("Hoàn tác nhãn mắt", None)):
            button = QPushButton(text)
            button.clicked.connect(lambda checked=False, value=label: self.correct(value))
            self.buttons.append(button)
            bar.addWidget(button)
        layout.addLayout(bar)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        self.selector.currentIndexChanged.connect(self.show_face)

    def refresh(self, photos, enabled):
        selected = self.selector.currentData()
        self.selector.blockSignals(True)
        self.selector.clear()
        self.rows = {}
        if enabled:
            for photo in photos:
                if photo["status"] != "OK" or "METRICS_CACHE_STALE_REANALYZE" in photo.get("diagnostics", ()):
                    continue
                for face in photo.get("face_evidence", {}).get("face_observations", ()):
                    fid = face.get("face_id")
                    pitch = measured_pitch(face)
                    if not fid or pitch is None:
                        continue
                    key = (photo["asset_id"], fid)
                    self.rows[key] = (photo, face, pitch)
                    self.selector.addItem(f"{photo['primary']['relative']} · {fid}", key)
            self.show_report()
        if selected and tuple(selected) in self.rows:
            self.selector.setCurrentIndex(list(self.rows).index(tuple(selected)))
        self.selector.blockSignals(False)
        self.show_face()

    def show_report(self):
        r = self.service.pitch_report()
        text = f"{r.count}/{MIN_CORRECTIONS} nhãn mắt · {r.shoots} buổi độc lập."
        if r.threshold is None:
            text += " Dùng ngưỡng góc cúi mặc định 15°. Kiểm định cần ít nhất hai buổi."
        else:
            text += f" Phiên phân tích mới sẽ dùng góc cúi {r.threshold:g}°."
        if r.heldout_errors is not None:
            text += f" Trên các buổi kiểm định, máy mặc định sai {r.baseline_errors} lần, ngưỡng học sai {r.heldout_errors} lần."
        self.progress.setText(text)

    def show_face(self, *_):
        self.crop.clear()
        key = self.selector.currentData()
        row = self.rows.get(tuple(key)) if key else None
        self.event = 0
        for button in self.buttons:
            button.setEnabled(False)
        if not row:
            self.info.setText("Chưa có crop rõ của cả hai mắt với số đo góc cúi phù hợp.")
            return
        photo, face, pitch = row
        self.event, current = self.service.last_eye(self.run_id, photo["asset_id"], face["face_id"])
        crop = QPixmap()
        try:
            crop.loadFromData(base64.b64decode(face["eye_crop_jpeg"], validate=True), "JPEG")
        except (ValueError, TypeError, binascii.Error):
            pass
        if not crop.isNull():
            self.crop.setPixmap(crop.scaled(360, 165, Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation))
        self.buttons[0].setEnabled(not crop.isNull())
        self.buttons[1].setEnabled(not crop.isNull())
        self.buttons[2].setEnabled(bool(self.event))
        label = "Chưa xác nhận" if current is None else ("Nhìn xuống do cúi đầu" if current else "Không do cúi đầu")
        self.info.setText(f"Góc đầu đo được {pitch:g}° · {label}")

    def correct(self, value):
        key = self.selector.currentData()
        if not key:
            return
        photo, face, _ = self.rows[tuple(key)]
        try:
            self.service.correct_eye(self.run_id, photo["asset_id"], face["face_id"], value,
                                     photo_revision=photo["decision"]["revision"], expected_event=self.event)
        except (ValueError, sqlite3.Error) as exc:
            self.error.setText(str(exc))
            return
        self.error.clear()
        self.show_face()
        self.show_report()
