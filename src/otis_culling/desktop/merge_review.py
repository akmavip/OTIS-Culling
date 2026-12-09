"""Choose a base and face donors in the currently saved session."""
from __future__ import annotations

from copy import deepcopy
import sqlite3
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout)

from ..culling import merge_review as merge
from ..culling.scenes import has_deliverable_source
from ..workflows.reclassification_evidence import source_matches_saved
from ..media.thumbnail_service import ThumbnailService

EYES = {"OPEN": "Mở", "CLOSED": "Nhắm", "SQUINT_SMILE": "Nheo khi cười", "HEAD_DOWN": "Cúi",
        "UNKNOWN": "Khó xác định"}


def scene_groups(window):
    records = window.model.analyses
    selected = {r.asset.asset_id for ix in window.grid.selectedIndexes() if (r := window.model.get(ix))}
    groups = {}
    for r in records:
        if r.status != "OK":
            continue
        scene = r.quality_evidence.get("burst_v3", {}).get("scene_id") or r.decision.group_id
        if scene:
            groups.setdefault(scene, []).append(r)
    by_id = {r.asset.asset_id: r for r in records if r.status == "OK"}
    scopes = {frozenset(r.asset.asset_id for r in rows) for rows in groups.values() if len(rows) > 1}
    for scope in merge.manual_scopes(records):
        if len(scope) >= 2 and set(scope) <= by_id.keys() and frozenset(scope) not in scopes:
            groups["Đã ghim · " + scope[0]] = [by_id[key] for key in scope]
            scopes.add(frozenset(scope))
    picked = [r for r in records if r.asset.asset_id in selected and r.status == "OK"]
    if len(picked) >= 2 and frozenset(r.asset.asset_id for r in picked) not in scopes:
        groups["Vùng chọn"] = picked
    return sorted(((k, rows) for k, rows in groups.items() if len(rows) >= 2),
                  key=lambda pair: (set(r.asset.asset_id for r in pair[1]) != selected,
                                    not any(r.asset.asset_id in selected for r in pair[1])))


def usable_pair(base, by_id, pair):
    donor = by_id.get(pair.get("donor"))
    if donor is None or donor is base or donor.decision.override is False:
        return False
    for record, role in ((base, "target"), (donor, "donor")):
        face = merge.faces(record).get(pair.get(role + "_face"))
        rect = pair.get(role + "_crop")
        if not face or not merge.valid_rect(rect) or tuple(rect) != tuple(face["face_region"]):
            return False
    return True


STATES = {
    "SOURCE_SELECTED": "Đã chọn nguồn — chưa chọn vùng",
    "REGIONS_SET": "Đã thiết lập vùng",
    "SOURCE_RECHECK": "Cần kiểm tra lại nguồn",
}


def merge_review_entries(records, run_id):
    """Project pending pairs, saved plans and unusable sources without changing evidence."""
    by_id = {r.asset.asset_id: r for r in records}
    scenes = {}
    for key, record in by_id.items():
        scene = record.quality_evidence.get("burst_v3", {}).get("scene_id") or record.decision.group_id
        if scene:
            scenes.setdefault(scene, []).append(key)
    scopes = {key: scope for scope in merge.manual_scopes(records, include_pending=False) for key in scope}
    pending = {pair for r in records if (pair := merge.pending_pair(r))}
    covered = set()
    entries = []

    def ready(key):
        row = by_id.get(key)
        return row is not None and has_deliverable_source(row) and row.decision.override is not False

    for key, base in sorted(by_id.items()):
        saved = base.quality_evidence.get(merge.PLAN)
        plan = saved or base.quality_evidence.get(merge.REQUESTED)
        if not plan or plan.get("base") != key or not plan.get("assignments"):
            continue
        participants = merge.plan_ids(plan)
        scene = base.quality_evidence.get("burst_v3", {}).get("scene_id") or base.decision.group_id
        scope = scopes.get(key, scenes.get(scene, ()))
        ids = tuple(sorted(participants | {
            i for i in scope if i in by_id and not by_id[i].quality_evidence.get(merge.PLAN)
        }))
        matching_pairs = {pair for pair in pending if set(pair) <= participants}
        covered.update(matching_pairs)
        pair_key = tuple(sorted(participants))
        entry_key = ((run_id, "pair", *pair_key) if pair_key in matching_pairs
                     else (run_id, "plan", key, *ids))
        usable = (saved and all(ready(i) for i in participants)
                  and all(usable_pair(base, by_id, pair) for pair in plan["assignments"]))
        entries.append({"entry_key": entry_key, "asset_ids": ids, "base_id": key,
                        "state": "REGIONS_SET" if usable else "SOURCE_RECHECK"})

    for pair in sorted(pending - covered):
        usable = all(ready(i) and merge.pending_pair(by_id[i]) == pair for i in pair)
        entries.append({"entry_key": (run_id, "pair", *pair), "asset_ids": pair, "base_id": None,
                        "state": "SOURCE_SELECTED" if usable else "SOURCE_RECHECK"})
    return sorted(entries, key=lambda entry: entry["entry_key"])


def active_groups(records):
    """Compatibility view of usable plans, with the base first."""
    by_id = {r.asset.asset_id: r for r in records}
    groups = []
    for entry in merge_review_entries(records, ""):
        if entry["state"] == "REGIONS_SET":
            base = entry["base_id"]
            groups.append((base, [by_id[base], *(by_id[i] for i in entry["asset_ids"] if i != base)]))
    return groups


def update_merge_button(window):
    button = window.merge_button
    ready = window.analysis_finished and bool(window._active_catalog_run_id)
    button.setEnabled(ready)
    # v11.18 PD-10: hidden while the progress page is shown.
    button.setVisible(window.settings.workflow_version >= 3 and window.live_lanes.isHidden())
    count = len(merge_review_entries(window.model.analyses, window._active_catalog_run_id)) if ready else 0
    button.setText(f"Nhóm cần ghép ({count})")
    button.setAccessibleName(button.text())


def frame_label(rec):
    return f"{rec.asset.relative_path} · {rec.asset.media_type} · {rec.asset.root.name}"


def update_window(window, staged):
    selected = {r.asset.asset_id for ix in window.grid.selectedIndexes() if (r := window.model.get(ix))}
    for rec in staged:
        window.model.upsert(rec)
        window.grid.card_delegate.invalidate(rec.asset.asset_id)
    window._refilter_preserving_selection(selected)
    window._refresh_counters()
    window.grid.viewport().update()


def fill_combo(combo, choices, preferred=None):
    blocked = combo.blockSignals(True)
    try:
        combo.clear()
        for label, value in choices:
            combo.addItem(label, value)
        idx = combo.findData(preferred)
        if idx >= 0:
            combo.setCurrentIndex(idx)
    finally:
        combo.blockSignals(blocked)


class MergeDialog(QDialog):
    def __init__(self, window, groups=None):
        super().__init__(window)
        self.window = window
        self.thumbnails = ThumbnailService()
        self.run_id = window._active_catalog_run_id
        self._manual_groups = None if groups is None else [
            {"entry_key": (self.run_id, "selection", key),
             "asset_ids": tuple(r.asset.asset_id for r in rows), "base_id": None,
             "state": "SOURCE_SELECTED"} for key, rows in groups
        ]
        self.entries = []
        self.rows = []
        self.by_id = {}
        self.plan = None
        self.current_entry = None
        self.setWindowTitle("Nhóm cần ghép")
        self.resize(990, 630)
        outer = QVBoxLayout(self)
        body = QHBoxLayout()
        outer.addLayout(body, 1)
        self.group_list = QListWidget()
        self.group_list.setAccessibleName("Danh sách nhóm cần ghép")
        self.group_list.setIconSize(QSize(56, 44))
        self.group_list.setMinimumWidth(230)
        self.group_list.setMaximumWidth(300)
        self.group_list.setWordWrap(True)
        body.addWidget(self.group_list)
        layout = QVBoxLayout()
        body.addLayout(layout, 1)
        self.matrix = QTableWidget()
        self.matrix.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.matrix, 1)
        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.pairs = QComboBox()
        self.pairs.setAccessibleName("Cặp mặt trong kế hoạch")
        self.pairs.currentIndexChanged.connect(self.choose_pair)
        layout.addWidget(self.pairs)
        form = QFormLayout()
        self.base, self.target, self.donor, self.source = (QComboBox() for _ in range(4))
        for label, control in (("Ảnh nền", self.base), ("Mặt cần thay", self.target),
                               ("Ảnh cho mặt", self.donor), ("Mặt lấy từ ảnh cho", self.source)):
            form.addRow(label, control)
        layout.addLayout(form)
        crops = QHBoxLayout()
        self.crops = (QLabel(), QLabel())
        for label in self.crops:
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setFixedHeight(85)
            crops.addWidget(label)
        layout.addLayout(crops)
        buttons = QHBoxLayout()
        self.edit_actions = []
        for label, fn in (("Ghim cặp mặt này", self.pin), ("Gỡ danh sách ghép", lambda: self.change(None)),
                          ("Hoàn tác ghép", self.undo), ("Xuất cho retouch…", self.export)):
            button = QPushButton(label)
            button.clicked.connect(fn)
            buttons.addWidget(button)
            self.edit_actions.append(button)
        layout.addLayout(buttons)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        outer.addWidget(close)
        self.group_list.currentRowChanged.connect(self._load_entry)
        self.base.currentIndexChanged.connect(self.choose_base)
        self.donor.currentIndexChanged.connect(self.choose_donor)
        self.target.currentIndexChanged.connect(self.show_crops)
        self.source.currentIndexChanged.connect(self.show_crops)
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.timeout.connect(self.reload)
        if groups is None:
            window.model.modelReset.connect(self._schedule_reload)
            window.model.recordUpdated.connect(self._schedule_reload)
        self.reload()

    def _schedule_reload(self, *_):
        self._reload_timer.start(0)

    def reload(self):
        selected = self.current_entry["entry_key"] if self.current_entry else None
        previous_row = max(0, self.group_list.currentRow())
        self.entries = self._manual_groups if self._manual_groups is not None else (
            merge_review_entries(self.window.model.analyses, self.run_id)
            if self.window._active_catalog_run_id == self.run_id else []
        )
        self.group_list.blockSignals(True)
        self.group_list.clear()
        for entry in self.entries:
            records = [row for key in entry["asset_ids"] if (row := self.window.model.find(key)) is not None]
            cover = self.window.model.find(entry["base_id"]) or (records[0] if records else None)
            names = ", ".join(row.asset.path.name for row in records)
            title = f"{names}\n{STATES[entry['state']]}"
            item = QListWidgetItem(title)
            item.setToolTip(title)
            item.setSizeHint(QSize(218, 60))
            if cover is not None:
                png = cover.thumbnail_png
                if not png and entry["state"] != "SOURCE_RECHECK":
                    png = self.thumbnails.get(cover.asset, size=96).png
                pixmap = QPixmap()
                if png and pixmap.loadFromData(png):
                    item.setIcon(QIcon(pixmap))
            self.group_list.addItem(item)
        row = next((i for i, entry in enumerate(self.entries) if entry["entry_key"] == selected),
                   min(previous_row, len(self.entries) - 1))
        self.group_list.setCurrentRow(row)
        self.group_list.blockSignals(False)
        self._load_entry(row)

    def _load_entry(self, row):
        self.current_entry = self.entries[row] if 0 <= row < len(self.entries) else None
        ids = self.current_entry["asset_ids"] if self.current_entry else ()
        self.rows = [r for key in ids if (r := self.window.model.find(key)) is not None]
        self.by_id = {r.asset.asset_id: r for r in self.rows}
        can_edit = (self.current_entry is not None and self.current_entry["state"] != "SOURCE_RECHECK"
                    and len(self.rows) >= 2)
        for control in (self.base, self.target, self.donor, self.source, self.pairs):
            control.setEnabled(can_edit)
        pin, remove, undo, export = self.edit_actions
        pin.setEnabled(can_edit)
        export.setEnabled(can_edit)
        complete_scope = self.current_entry is not None and len(self.rows) >= 2 and len(self.rows) == len(ids)
        remove.setEnabled(complete_scope)
        undo.setEnabled(complete_scope)
        base = self.by_id.get(self.current_entry["base_id"]) if self.current_entry else None
        self.plan = (base.quality_evidence.get(merge.PLAN) if base else merge.current_plan(self.rows)) if can_edit else None
        if self.plan and not merge.plan_ids(self.plan) <= self.by_id.keys():
            self.plan = None
        columns = []
        cells = []
        for rec in self.rows:
            row = {}
            for fid, face in merge.faces(rec).items():
                track = face.get("scene_person_id") if face.get("match_confidence") == "HIGH" else None
                label = str(track) if track else f"{fid} @ {rec.asset.relative_path}"
                if label not in columns:
                    columns.append(label)
                row[label] = face
            cells.append(row)
        self.matrix.clear()
        self.matrix.setRowCount(len(self.rows))
        self.matrix.setColumnCount(len(columns) + 1)
        self.matrix.setHorizontalHeaderLabels(["Ảnh"] + columns)
        for i, (rec, row) in enumerate(zip(self.rows, cells)):
            self.matrix.setItem(i, 0, QTableWidgetItem(frame_label(rec)))
            for j, c in enumerate(columns, 1):
                face = row.get(c)
                value = EYES.get(face.get("eye_status"), "Khó xác định") if face else "—"
                if face and face.get("match_confidence") != "HIGH":
                    value += " · đối tay"
                self.matrix.setItem(i, j, QTableWidgetItem(value))
        self.matrix.resizeColumnsToContents()
        choices = [(frame_label(r), r.asset.asset_id) for r in self.rows]
        fill_combo(self.base, choices, self.plan["base"] if self.plan else None)
        self.choose_base()
        if self.plan:
            base = self.by_id.get(self.plan["base"])
            labels = [f"{p['target_face']} ← {frame_label(self.by_id[p['donor']])} ({p['donor_face']})"
                      for p in self.plan["assignments"] if p["donor"] in self.by_id]
            for idx, pair in enumerate(self.plan["assignments"]):
                target = merge.faces(base).get(pair["target_face"], {})
                reason = ("Đối chiếu tay" if pair.get("source") == "MANUAL" else
                          "Mắt nhắm → mở" if target.get("eye_status") == "CLOSED" else "Mặt bị che")
                labels[idx] += f" · {pair.get('person') or pair['target_face']} · {reason}"
            pinned = bool(base and base.quality_evidence.get(merge.REQUESTED))
            self.note.setText(("Đã ghim" if pinned else "Đề xuất") + " · Nền " + frame_label(base))
            fill_combo(self.pairs, [(label, idx) for idx, label in enumerate(labels)])
            self.choose_pair()
        elif self.current_entry is None:
            self.note.setText("Chưa có nhóm cần ghép.")
        elif self.current_entry["state"] == "SOURCE_RECHECK":
            self.note.setText(STATES["SOURCE_RECHECK"])
        elif any(r.quality_evidence.get(merge.REQUESTED) for r in self.rows):
            self.note.setText("Danh sách ghép tạm dừng vì ảnh nền hoặc ảnh cho mặt đã khóa Bỏ.")
        else:
            self.note.setText("Chưa có cặp cho mặt đủ bằng chứng. Đối chiếu hai vùng mặt rồi ghim tay nếu phù hợp.")

        self.pairs.setVisible(bool(self.plan))

    def choose_pair(self):
        idx = self.pairs.currentData()
        if self.plan is None or idx is None:
            return
        pair = self.plan["assignments"][idx]
        self.base.setCurrentIndex(self.base.findData(self.plan["base"]))
        self.target.setCurrentIndex(self.target.findData(pair["target_face"]))
        self.donor.setCurrentIndex(self.donor.findData(pair["donor"]))
        self.source.setCurrentIndex(self.source.findData(pair["donor_face"]))
        self.show_crops()

    def face_choices(self, key):
        return [(f"{face.get('scene_person_id') or fid} · {fid} · {EYES.get(face.get('eye_status'), 'Khó xác định')}",
                 fid) for fid, face in merge.faces(self.by_id[key]).items()] if key in self.by_id else []

    def choose_base(self):
        key = self.base.currentData()
        fill_combo(self.target, self.face_choices(key))
        fill_combo(self.donor, [(frame_label(r), k) for k, r in self.by_id.items() if k != key])
        self.choose_donor()

    def choose_donor(self):
        fill_combo(self.source, self.face_choices(self.donor.currentData()))
        self.show_crops()

    def show_crops(self):
        for label, frame, item in zip(self.crops, (self.base, self.donor), (self.target, self.source)):
            rec = self.by_id.get(frame.currentData())
            face = merge.faces(rec).get(item.currentData()) if rec else None
            region = face.get("face_region", ()) if face else ()
            rect = ", ".join(f"{v:.3f}" for v in region)
            description = f"{frame.currentText()} · {item.currentText()} · x, y, rộng, cao: {rect}"
            label.setToolTip(description)
            label.setAccessibleDescription(description)
            label.setText("Thiếu crop")
            if face and self.base.isEnabled():
                png = rec.thumbnail_png or self.thumbnails.get(rec.asset, 512).png
                image = QPixmap()
                if png and image.loadFromData(png):
                    x, y, w, h = face["face_region"]
                    crop = image.copy(int(x*image.width()), int(y*image.height()),
                                      max(1, int(w*image.width())), max(1, int(h*image.height())))
                    label.setPixmap(crop.scaled(150, 84, Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation))

    def pin(self):
        base, donor = self.base.currentData(), self.donor.currentData()
        target = merge.faces(self.by_id[base]).get(self.target.currentData())
        source = merge.faces(self.by_id[donor]).get(self.source.currentData())
        if not target or not source:
            self.note.setText("Cần vùng mặt đo được ở cả hai ảnh.")
            return
        pairs = [deepcopy(p) for p in (self.plan or {}).get("assignments", ())
                 if self.plan["base"] == base and p["target_face"] != str(target["face_id"])]
        pairs.append(merge.assignment(target, donor, source, "MANUAL"))
        self.change({"base": base, "assignments": pairs})

    def change(self, plan, *, undo=False):
        try:
            if self.window._active_catalog_run_id != self.run_id:
                raise ValueError("Phiên đã thay đổi.")
            if plan is not None:
                if not self.base.isEnabled():
                    raise ValueError(STATES["SOURCE_RECHECK"])
                saved = {r.asset.asset_id: r for r in self.window._current_transfer_records(self.run_id)}
                for key in merge.plan_ids(plan):
                    row = saved.get(key)
                    if (row is None or not has_deliverable_source(row)
                            or not source_matches_saved(row)):
                        raise ValueError(STATES["SOURCE_RECHECK"])
            fresh = merge.save_plan(self.window.session_catalog, self.run_id, self.rows,
                                    self.window.settings, plan, undo=undo)
            update_window(self.window, fresh)
            self.reload()
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.note.setText(str(exc))

    def undo(self):
        self.change(None, undo=True)

    def export(self):
        if not self.plan:
            self.note.setText("Ghim cặp ảnh trước khi xuất.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Bàn giao retouch", "OTIS-retouch.zip", "ZIP (*.zip)")
        if not path:
            return
        try:
            records = self.window._current_transfer_records(self.run_id)
            merge.export_plan(path, [r for r in records if r.asset.asset_id in self.by_id])
            self.note.setText("Đã xuất danh sách file gốc và crop mặt vào " + path)
        except (OSError, ValueError, RuntimeError, ImportError) as exc:
            self.note.setText(str(exc))


def open_merge_review(window):
    groups = scene_groups(window)
    if not window.analysis_finished or not window._active_catalog_run_id or not groups:
        window.status_label.setText("Chờ chốt phiên, rồi chọn một cảnh hoặc hai ảnh có mặt để ghép.")
        return
    MergeDialog(window, groups).exec()

def open_active_merge_review(window):
    if merge_review_entries(window.model.analyses, window._active_catalog_run_id):
        MergeDialog(window).exec()
        return
    picker = QDialog(window)
    picker.setWindowTitle("Nhóm cần ghép (0)")
    layout = QVBoxLayout(picker)
    layout.addWidget(QLabel("Chưa có cặp mặt phù hợp"))
    choices = [(frame_label(r), r.asset.asset_id) for r in window.model.analyses
               if r.status == "OK" and r.decision.override is not False and merge.faces(r)]
    selected = {r.asset.asset_id for ix in window.grid.selectedIndexes() if (r := window.model.get(ix))}
    choices.sort(key=lambda entry: entry[1] not in selected)
    form = QFormLayout()
    layout.addLayout(form)
    base, donor = QComboBox(), QComboBox()
    fill_combo(base, choices)
    def donors():
        fill_combo(donor, [entry for entry in choices if entry[1] != base.currentData()])
    donors()
    base.currentIndexChanged.connect(donors)
    form.addRow("Ảnh nền", base)
    form.addRow("Ảnh cho mặt", donor)
    compare = QPushButton("So hai ảnh bằng tay")
    compare.setEnabled(len(choices) >= 2)
    if len(choices) < 2:
        layout.addWidget(QLabel("Cần hai ảnh có vùng mặt đã đo để đối chiếu."))
    compare.clicked.connect(picker.accept)
    layout.addWidget(compare)
    close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    close.rejected.connect(picker.reject)
    layout.addWidget(close)
    if picker.exec() == QDialog.DialogCode.Accepted:
        rows = [window.model.find(combo.currentData()) for combo in (base, donor)]
        MergeDialog(window, [("Vùng chọn", rows)]).exec()
