"""Review a scene's measured people and apply photographer intent to matched frames."""
from __future__ import annotations

import base64
from collections import defaultdict
from copy import deepcopy
from math import atan, degrees, radians, tan
import sqlite3

from PySide6.QtCore import Qt, QSignalBlocker, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget)

from ..media.face_evidence import FaceRegion, project_roi
from ..models.face_observations import overall_eye_status, scene_eye_status
from ..models.scene_subjects import (EYE_LABELS, INTENTS, REGIONS, ROLES, SCENE_CODES,
                                     analyze_scene_subjects, subjects, update_policy)


def slope_text(angle):
    return "∞ %" if abs(angle) >= 90 else f"{100*tan(radians(abs(angle))):.1f} %"


class TiltTolerance(QWidget):
    def __init__(self, angle):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setAccessibleName("Cho phép khung nghiêng (%)")
        self.readout = QLabel()
        layout.addWidget(self.slider)
        layout.addWidget(self.readout)
        layout.addWidget(angle)
        self.slider.valueChanged.connect(lambda percent: angle.setValue(degrees(atan(percent / 100))))
        def sync(value):
            with QSignalBlocker(self.slider):
                self.slider.setValue(100 if value >= 45 else round(100*tan(radians(value))))
            self.readout.setText(slope_text(value))
        angle.valueChanged.connect(sync)
        sync(angle.value())


class EyeThreshold(QWidget):
    def __init__(self, settings, records, sensitivity):
        super().__init__()
        self.settings = settings
        self.sensitivity = sensitivity
        self.measured = [(row.asset.asset_id, f) for row in records
                         for f in row.face_evidence.get("face_observations", [])
                         if f.get("significance") != "BACKGROUND"]
        self.studio_pitch_deg = settings.studio_pitch_deg if settings.learn_preferences else None
        self.original = [scene_eye_status(f, settings.eye_sensitivity, settings.minimum_eye_openness, self.studio_pitch_deg)
                         for _, f in self.measured]
        prior_by_photo = defaultdict(set)
        for (key, _), status in zip(self.measured, self.original):
            prior_by_photo[key].add(status)
        self.prior_by_photo = {key: overall_eye_status(values) for key, values in prior_by_photo.items()}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(4, 35)
        self.slider.setValue(round(100 * settings.minimum_eye_openness))
        self.slider.setAccessibleName("Độ mở mắt tối thiểu (EAR)")
        self.note = QLabel()
        layout.addWidget(self.slider)
        layout.addWidget(self.note)
        self.preview = QLabel()
        self.preview.setAccessibleName("Crop mắt đã đo")
        layout.addWidget(self.preview)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.refresh)
        self.slider.valueChanged.connect(lambda _: self.timer.start())
        sensitivity.valueChanged.connect(lambda _: self.timer.start())
        self.refresh()

    def refresh(self):
        ear = self.slider.value() / 100
        proposed = defaultdict(set)
        face_changes = 0
        example = default = None
        for i, (key, face) in enumerate(self.measured):
            before = self.original[i]
            after = scene_eye_status(face, self.sensitivity.value(), ear, self.studio_pitch_deg)
            if default is None and face.get("eye_crop_jpeg"):
                default = (face, before, after)
            proposed[key].add(after)
            if before != after:
                face_changes += 1
                if example is None and face.get("eye_crop_jpeg"):
                    example = (face, before, after)
        changed = sum(overall_eye_status(values) != self.prior_by_photo[key] for key, values in proposed.items())
        self.note.setText(f"EAR {ear:.2f} · {changed} ảnh đổi nhãn tổng thể · {face_changes} mặt đổi nhãn mắt")
        self.preview.clear()
        if example or default:
            face, before, after = example or default
            self.note.setText(self.note.text() + f"\nCùng vùng mắt · {EYE_LABELS[before]} → {EYE_LABELS[after]}")
            preview = QPixmap()
            if preview.loadFromData(base64.b64decode(face["eye_crop_jpeg"]), "JPEG"):
                self.preview.setPixmap(preview)
        else:
            self.note.setText(self.note.text() + " · Chưa có crop mắt trong phiên.")


HEAD = {"FRONT": "hướng máy", "SIDE": "quay ngang", "DOWN": "cúi", "UNKNOWN": "chưa rõ"}
GAZE = {"CAMERA": "hướng máy", "SIDE": "sang bên", "DOWN": "nhìn xuống", "UNKNOWN": "chưa rõ"}
COVER = {"": "Chưa đánh dấu", "FOREHEAD_HAIR": "Tóc ngang trán", "LEFT_HAIR": "Tóc che mắt trái",
         "RIGHT_HAIR": "Tóc che mắt phải", "HAND": "Tay che mặt",
         "FLOWERS": "Bó hoa che mặt có chủ ý", "FOREGROUND": "Vật tiền cảnh che mặt"}


def group_regions(record, size):
    evidence = record.quality_evidence.get("outsider_group", {})
    for field, label in (("members", "Cụm chính"), ("outsiders", "Tách cụm")):
        for key in evidence.get(field, []):
            box = evidence.get("boxes", {}).get(key)
            rect = project_roi(FaceRegion(record.asset.asset_id, key, box), display_size=size)
            if rect:
                yield label, key, rect


def measured_review_regions(record, focus, size):
    """Specific review rectangles in verified, upright display coordinates."""
    result = [(label, rect) for label, _, rect in group_regions(record, size)] if focus == "POSSIBLE_OUTSIDER" else []
    for i, person in enumerate(subjects(record), 1):
        if person.get("significance") == "BACKGROUND":
            continue
        boxes = list(person.get("review_regions", []))
        if person.get("body_region"):
            boxes.append(dict(code="FACE_NOT_VISIBLE", region="body", box=person["body_region"]))
        for item in boxes:
            if focus and item["code"] != focus or not item.get("box"):
                continue
            rect = project_roi(FaceRegion(record.asset.asset_id, str(i), item["box"]), display_size=size)
            if rect:
                name = REGIONS.get(item["region"], "thân người" if item["region"] == "body" else "hướng nhìn")
                result.append((f"Người {i} · {name}", rect))
    return result


class SceneSubjectDialog(QDialog):
    def __init__(self, record, members, parent=None):
        super().__init__(parent)
        self.record = record
        self.members = {r.asset.asset_id:r for r in members}
        self.people = subjects(record)
        self.policy = record.quality_evidence.get("subject_policy", {})
        self.roles, self.annotations = {}, {}
        self.setWindowTitle("Người và góc máy trong cảnh")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.intent = self._combo(INTENTS, self.policy.get("intent", record.quality_evidence.get("effective_scene_intent", "NATURAL")))
        form.addRow("Ý đồ của cảnh", self.intent)
        angle = record.quality_evidence.get("frame_tilt", {}).get("measured_degrees")
        form.addRow("Độ nghiêng khung", QLabel("Chưa đo được" if angle is None else f"{angle:.1f}° · {slope_text(angle)}"))
        self.accept_tilt = QCheckBox("Chấp nhận góc này cho cả cảnh")
        self.accept_tilt.setChecked(self.policy.get("accept_tilt", False))
        self.accept_tilt.setEnabled(angle is not None or self.accept_tilt.isChecked())
        layout.addWidget(self.accept_tilt)
        self.selector = QComboBox()
        self.selector.addItems([f"Người {i+1} · {EYE_LABELS.get(p.get('eye_status'), 'Chưa thấy mặt')}"
                                for i, p in enumerate(self.people)])
        form.addRow("Vị trí trong ảnh", self.selector)
        self.role = self._combo(ROLES, "AUTO")
        self.cover = self._combo(COVER, "")
        form.addRow("Vai trò trong loạt", self.role)
        form.addRow("Ghi nhận trong ảnh này", self.cover)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.note)
        previews = QHBoxLayout()
        self.image, self.peer_image = QLabel(), QLabel()
        previews.addWidget(self.image)
        previews.addWidget(self.peer_image)
        layout.addLayout(previews)
        self.error = QLabel()
        layout.addWidget(self.error)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText("Áp dụng cho cảnh")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Đóng")
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.selector.currentIndexChanged.connect(self.select)
        self.role.currentIndexChanged.connect(self._stage_role)
        self.cover.currentIndexChanged.connect(self._stage_annotation)
        self.select(self.selector.currentIndex())

    @staticmethod
    def _combo(options, selected):
        combo = QComboBox()
        for value, label in options.items():
            combo.addItem(label, value)
        combo.setCurrentIndex(max(0, combo.findData(selected)))
        return combo

    def _stage_role(self, _):
        if self.people:
            self.roles[self.people[self.selector.currentIndex()]["face_id"]] = self.role.currentData()

    def _stage_annotation(self, _):
        if self.people:
            self.annotations[self.people[self.selector.currentIndex()]["face_id"]] = self.cover.currentData()

    @staticmethod
    def _preview(label, row, person):
        label.clear()
        if row is None:
            return
        frame = QPixmap()
        if not frame.loadFromData(row.thumbnail_png, "PNG"):
            return
        frame = frame.scaled(340, 235, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        painter = QPainter(frame)
        try:
            items = [person.get("face_region") or person.get("body_region")]
            items += [r["box"] for r in person.get("review_regions", []) if r["region"] in REGIONS]
            for i, box in enumerate(items):
                if box:
                    rect = project_roi(FaceRegion(row.asset.asset_id, "", box), display_size=(frame.width(), frame.height()))
                    if rect:
                        painter.setPen(QPen(QColor("#f5c566" if i == 0 else "#fa665f"), 2))
                        painter.drawRect(*(round(x) for x in rect))
            for label, _, rect in group_regions(row, (frame.width(), frame.height())):
                painter.setPen(QPen(QColor("#40e0c0" if label == "Cụm chính" else "#ff765f"), 2))
                x, y, w, h = (round(v) for v in rect)
                painter.drawRect(x, y, w, h)
                painter.drawText(x + 2, max(14, y - 2), label)
        finally:
            painter.end()
        label.setPixmap(frame)

    def select(self, index):
        if not 0 <= index < len(self.people):
            self.role.setEnabled(False)
            self.cover.setEnabled(False)
            self.note.setText("Chưa có vị trí người đã đo.")
            return
        person = self.people[index]
        key = person["face_id"]
        with QSignalBlocker(self.role), QSignalBlocker(self.cover):
            self.role.setCurrentIndex(self.role.findData(self.roles.get(key, self.policy.get("roles", {}).get(key, "AUTO"))))
            self.cover.setCurrentIndex(self.cover.findData(self.annotations.get(key, self.policy.get("annotations", {}).get(key, ""))))
        peer = self.members.get(person.get("comparison_asset_id"))
        notes = [f"Đầu {HEAD.get(person.get('head_direction'), 'chưa rõ')} · Mắt {GAZE.get(person.get('eye_gaze'), 'chưa rõ')}"]
        if person.get("eye_reference"):
            notes.append("Mốc mở mắt từ loạt" if person["eye_reference"] == "BURST" else "Mốc mở mắt chung")
        group = self.record.quality_evidence.get("outsider_group", {})
        if group:
            notes.append(group["reason"])
            if group["members"]:
                notes.append(f"Cụm chính {len(group['members'])} người · Ngưỡng tách > {group['threshold']:g} {group['unit']}.")
            for candidate in group["outsiders"]:
                number = next((i for i,p in enumerate(self.people, 1) if p["face_id"] == candidate), "?")
                notes.append(f"Người {number} cách cụm {group['distances'][candidate]:.2f} {group['unit']}.")
        notes.append("Áp dụng trên các ảnh đối sánh được người" if person.get("match_confidence") == "HIGH"
                     else "Chưa đối sánh chắc. Vai trò áp dụng tại vị trí này.")
        uncertain = [REGIONS[k] for k in REGIONS if person.get("visibility", {}).get(k) == "UNCERTAIN"]
        semantic = person.get("semantic_regions", {})
        for key, result in semantic.items():
            if result.get("state") == "HAIR_OVERLAP":
                notes.append("Tóc ngang trán" if key == "forehead" else "Nghi tóc che " + REGIONS.get(key, key))
            elif result.get("state") == "UNCERTAIN_FOREGROUND" and key != "forehead":
                notes.append("Nghi vật tiền cảnh che " + REGIONS.get(key, key))
        if uncertain:
            notes.append("Cần xem vùng " + ", ".join(uncertain))
        if peer:
            notes.append("Đối chiếu " + peer.asset.relative_path)
        self.note.setText("\n".join(notes))
        self._preview(self.image, self.record, person)
        other = next((p for p in subjects(peer) if p.get("scene_person_id") == person.get("scene_person_id")), {}) if peer else {}
        self._preview(self.peer_image, peer, other)


def open_scene_editor(detail):
    window = detail.parentWidget()
    while window is not None and not hasattr(window, "session_catalog"):
        window = window.parentWidget()
    if window is None:
        return
    record = window.model.find(detail.active_asset_id)
    if record is None:
        return
    scene_id = record.quality_evidence.get("burst_v3", {}).get("scene_id")
    members = [r for r in window.model.analyses if r.quality_evidence.get("burst_v3", {}).get("scene_id") == scene_id] if scene_id else [record]
    run_id = window._active_catalog_run_id
    from ..culling.delivery_context import delivery_closure, stage_delivery_changes
    closure = delivery_closure(window.model.analyses,members)
    expected = {r.asset.asset_id: r.decision.revision for r in window.model.analyses if r.asset.asset_id in closure}
    dialog = SceneSubjectDialog(record, members, detail)
    def save():
        try:
            if run_id is None or window._active_catalog_run_id != run_id or not window.analysis_finished:
                raise ValueError("Hãy chờ cảnh được xác nhận.")
            if set(expected).intersection(getattr(window, "_history_stale_ids", ())):
                raise ValueError("Tệp của cảnh đã thay đổi. Hãy phân tích lại trước khi áp dụng.")
            if any(window.model.find(key) is None or window.model.find(key).decision.revision != rev
                   for key, rev in expected.items()):
                raise ValueError("Cảnh đã thay đổi. Hãy mở lại để áp dụng.")
            staged = deepcopy(members)
            update_policy(staged, record.asset.asset_id, dialog.roles, dialog.annotations,
                          dialog.intent.currentData(), dialog.accept_tilt.isChecked())
            analyze_scene_subjects(staged, window.settings)
            if scene_id:
                from ..culling.merge_review import protect_complementary_sources
                from ..culling.scenes import refresh_scene_variants
                protect_complementary_sources(staged)
                refresh_scene_variants(staged, window.settings)
            staged=stage_delivery_changes(window.model.analyses,staged,invalidate=True)
            for row in staged:
                expected.setdefault(row.asset.asset_id,row.decision.revision)
                row.decision.revision += 1
            window.session_catalog.update_decisions(run_id, staged, expected_revisions=expected, persist_analysis=True)
            for row in staged:
                window.model.upsert(row)
            window._refresh_counters()
            detail.refresh_unbound_records(window.model)
            dialog.accept()
        except (KeyError, ValueError, OSError, sqlite3.Error) as exc:
            dialog.error.setText(str(exc))
    dialog.buttons.accepted.connect(save)
    dialog.exec()


def install_scene_button(detail, footer):
    button = QPushButton("Người và góc máy")
    button.clicked.connect(lambda: open_scene_editor(detail))
    footer.addWidget(button)
    return button
