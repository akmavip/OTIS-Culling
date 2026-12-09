"""Single confirmation for a suggested table-toast sequence."""
from dataclasses import replace

from PySide6.QtCore import QObject, QRectF, QThread, Qt, Slot
from PySide6.QtGui import QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QPushButton, QVBoxLayout

from ..culling.scenes import has_deliverable_source
from ..culling.table_toast import (
    TABLE_TOAST, TABLE_TOAST_KEEP, TABLE_TOAST_LEAD_DEFECT, TABLE_TOAST_UNCERTAIN, assess_leads,
    central_upper_faces, match_leads, suggest_table_toast, table_toast_marker, usable_faces,
)
from ..core import policy_disposition
from ..media.thumbnail_service import ThumbnailService
from ..models.face_identity import IdentityRun
from ..sources.fingerprints import FingerprintCancelled
from ..workflows.reclassification_evidence import source_matches_saved
from .evidence_validation_dialog import EvidenceValidationDialog


class TableToastWorker(QThread):
    def __init__(self, records, anchor, settings, lead_ids, parent):
        super().__init__(parent)
        self.records = records
        self.anchor = anchor
        self.settings = settings
        self.lead_ids = lead_ids
        self.result = None
        self.error = None
        self.awaiting_result = True

    def cancel(self):
        self.requestInterruption()

    def is_cancelled(self):
        return self.isInterruptionRequested()

    def run(self):
        try:
            if self.lead_ids is None:
                result = ThumbnailService().get_verified(self.anchor, size=400, cancel=self)
                if result.diagnostic == "SOURCE_STALE":
                    raise ValueError("Ảnh mẫu đã thay đổi. Hãy phân tích lại trước khi xác nhận.")
                if result.png is None:
                    raise ValueError("Không tải được ảnh mẫu đã xác minh.")
                payload = result.png
            else:
                payload = self._verify_leads()
            if not self.is_cancelled():
                self.result = payload
        except FingerprintCancelled:
            pass
        except ValueError as exc:
            self.error = str(exc)
        except Exception:
            self.error = "Không thể xác minh đoạn ảnh mời bàn."

    def _verify_leads(self):
        identity = IdentityRun(should_cancel=self.is_cancelled)
        anchors = identity.collect(self.anchor, requested_face_ids=self.lead_ids)
        states = {}
        for row in self.records:
            if self.is_cancelled():
                raise FingerprintCancelled()
            lead_ids = self.lead_ids if row is self.anchor else ()
            if row is not self.anchor and len(anchors) == 2:
                face_ids = tuple(usable_faces(row))
                vectors = identity.collect(row, requested_face_ids=face_ids)
                lead_ids = match_leads(self.lead_ids, anchors, face_ids, vectors)
            if not source_matches_saved(row, should_cancel=self.is_cancelled):
                raise ValueError("Có ảnh nguồn đã thay đổi. Hãy phân tích lại trước khi xác nhận.")
            states[row.asset.asset_id] = assess_leads(row, lead_ids, self.settings)
        # The reference may have changed while other photos were checked.
        if not source_matches_saved(self.anchor, should_cancel=self.is_cancelled):
            raise ValueError("Ảnh mẫu đã thay đổi. Hãy phân tích lại trước khi xác nhận.")
        return states


class TableToastDialog(QDialog):
    def __init__(self, records, anchor, png, parent):
        super().__init__(parent)
        self.setWindowTitle("Xác nhận đoạn mời bàn")
        self.setModal(True)
        layout = QVBoxLayout(self)
        heading = QLabel(f"{len(records)} ảnh · {records[0].asset.path.name} đến {records[-1].asset.path.name}")
        heading.setTextFormat(Qt.TextFormat.PlainText)
        heading.setWordWrap(True)
        layout.addWidget(heading)

        anchor_label = QLabel(f"Ảnh mẫu {anchor.asset.path.name}")
        anchor_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(anchor_label)
        photo = QLabel()
        photo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(photo)
        faces = list(usable_faces(anchor).items())
        suggested = central_upper_faces(anchor)[:3]
        faces.sort(key=lambda item: suggested.index(item[0]) if item[0] in suggested else len(suggested))
        pixmap = QPixmap.fromImage(QImage.fromData(png))
        if not pixmap.isNull():
            pixmap = pixmap.scaled(660, 425, Qt.AspectRatioMode.KeepAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)
            painter = QPainter(pixmap)
            try:
                for number, (_, face) in enumerate(faces, 1):
                    x, y, w, h = face["face_region"]
                    rect = QRectF(x * pixmap.width(), y * pixmap.height(),
                                  w * pixmap.width(), h * pixmap.height())
                    painter.setPen(QPen(Qt.GlobalColor.yellow, 2))
                    painter.drawRect(rect)
                    badge = QRectF(rect.x(), max(0, rect.y() - 18), 24, 18)
                    painter.fillRect(badge, Qt.GlobalColor.black)
                    painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(number))
            finally:
                painter.end()
            photo.setPixmap(pixmap)

        form = QFormLayout()
        self.bride, self.groom = QComboBox(), QComboBox()
        form.addRow("Cô dâu", self.bride)
        form.addRow("Chú rể", self.groom)
        layout.addLayout(form)
        guidance = QLabel("Các mặt gần tâm ảnh và nằm cao được ưu tiên. Xác nhận sẽ áp quy tắc chất lượng theo đôi chính.")
        guidance.setWordWrap(True)
        layout.addWidget(guidance)
        for selector, title in ((self.bride, "Cô dâu"), (self.groom, "Chú rể")):
            selector.setAccessibleName(title)
            selector.addItem("Chọn số trên ảnh", None)
            for number, (key, _) in enumerate(faces, 1):
                suffix = " · gợi ý" if key in suggested else ""
                selector.addItem(f"Mặt số {number}{suffix}", key)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        confirm = buttons.addButton("Xác nhận đoạn mời bàn", QDialogButtonBox.ButtonRole.AcceptRole)
        layout.addWidget(buttons)

        def refresh(*_):
            a, b = self.lead_ids()
            confirm.setEnabled(bool(a and b and a != b and not pixmap.isNull()))

        self.bride.currentIndexChanged.connect(refresh)
        self.groom.currentIndexChanged.connect(refresh)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        refresh()

    def lead_ids(self):
        return self.bride.currentData(), self.groom.currentData()


class TableToastController(QObject):
    def __init__(self, window, sidebar):
        super().__init__(window)
        self.window = window
        self.button = QPushButton("Gợi ý ảnh mời bàn…", window)
        self.button.setToolTip("Xác nhận đoạn và chọn cô dâu, chú rể trên một ảnh mẫu.")
        self.button.clicked.connect(self.open)
        self.button.hide()
        sidebar.addWidget(self.button)
        self._segments = []
        self._suggestion_key = None
        self._scope = None
        self._dialog = None

    def refresh(self, idle):
        w = self.window
        if not w.analysis_finished or not w._active_catalog_run_id:
            self._suggestion_key = None
            self._segments = []
        elif not w._history_loading:
            key = (w._active_catalog_run_id, w.model.analyses, w.settings)
            # List identity changes when a snapshot or the confirmation is published.
            if (self._suggestion_key is None or key[0] != self._suggestion_key[0]
                    or key[1] is not self._suggestion_key[1] or key[2] != self._suggestion_key[2]):
                self._segments = suggest_table_toast(w.model.analyses, w.settings)
                self._suggestion_key = key
        self.button.setVisible(bool(self._segments))
        self.button.setEnabled(bool(self._segments) and idle and self._scope is None
                               and w._settings_worker is None)

    def _run_scope(self):
        w = self.window
        return w._active_catalog_run_id, w._live_generation, w.source_folder, w.raw_folder, w.settings

    def _unchanged(self):
        w = self.window
        return (not w._close_pending and not w._history_loading and self._scope == self._run_scope()
                and not w.task_manager.conflicts_read(self._scope[2:4])
                and all(w.model.find(row.asset.asset_id) is row
                        and row.decision.revision == self._revisions[row.asset.asset_id]
                        and has_deliverable_source(row) for row in self._records))

    def open(self):
        w = self.window
        if (not self._segments or self._scope is not None or w._settings_worker is not None
                or not w.otis_actions._idle()):
            return
        active = w.model.get(w.grid.currentIndex())
        default = max(self._segments, key=len)
        keys = next((group for group in self._segments if active and active.asset.asset_id in group), default)
        rows = tuple(w.model.find(key) for key in keys)
        if any(row is None or not has_deliverable_source(row) for row in rows):
            return
        anchor = next((row for row in rows if row is active and len(usable_faces(row)) >= 2), None)
        if anchor is None:
            anchor = next((row for row in rows if len(usable_faces(row)) >= 2), None)
        if anchor is None:
            w.status_label.setText("Đoạn này chưa có ảnh mẫu đủ hai mặt để xác nhận.")
            return
        scope = self._run_scope()
        if w.task_manager.conflicts_read(scope[2:4]):
            w.status_label.setText("Nguồn đang có tác vụ ghi file. Hãy thử lại sau.")
            return
        self._scope = scope
        self._records = rows
        self._anchor = anchor
        self._revisions = {row.asset.asset_id: row.decision.revision for row in rows}
        self._start_worker(None)

    def _start_worker(self, lead_ids):
        w = self.window
        worker = TableToastWorker(self._records, self._anchor, self._scope[4], lead_ids, w)
        w._settings_worker = worker
        self._dialog = EvidenceValidationDialog(worker, w)
        self._dialog.setWindowTitle("Ảnh mời bàn")
        self._dialog.message.setText("Đang xác minh ảnh mẫu…" if lead_ids is None
                                     else "Đang đối chiếu đôi chính và xác minh ảnh nguồn…")
        worker.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self._dialog.show()
        worker.start()
        w.otis_actions._refresh_gates()

    @Slot()
    def _finished(self):
        w = self.window
        worker = self.sender()
        if worker is not w._settings_worker:
            return
        worker.awaiting_result = False
        w._settings_worker = None
        progress = self._dialog
        self._dialog = None
        progress.done(QDialog.DialogCode.Accepted)
        progress.deleteLater()
        worker.deleteLater()
        if worker.is_cancelled() or worker.result is None or not self._unchanged():
            if not w._close_pending:
                w.status_label.setText(worker.error or "Đoạn mời bàn chưa được lưu.")
            self._finish_action()
            return
        if worker.lead_ids is None:
            dialog = TableToastDialog(self._records, self._anchor, worker.result, w)
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            lead_ids = dialog.lead_ids()
            dialog.deleteLater()
            if accepted and self._unchanged():
                self._start_worker(lead_ids)
                return
        else:
            self._publish(worker.result)
        self._finish_action()

    def _publish(self, states):
        from sqlite3 import Error as SQLiteError

        w = self.window
        staged = []
        protected = {
            key for row in w.model.analyses
            for key in (row.quality_evidence.get("burst_v3", {}).get("representative_id"),
                        row.quality_evidence.get("delivery_v9", {}).get("replacement_asset_id")) if key
        }
        for row in self._records:
            key = row.asset.asset_id
            marker = table_toast_marker(states[key], reject_clear_defect=key not in protected)
            quality = dict(row.quality_evidence, **{TABLE_TOAST: marker})
            decision = replace(row.decision, revision=row.decision.revision + 1)
            action, reason = policy_disposition(row.status, decision, quality)
            quality["policy_result"] = dict(quality["policy_result"], final_action=action, final_reason=reason)
            staged.append(replace(row, decision=decision, quality_evidence=quality))
        try:
            w.session_catalog.update_decisions(self._scope[0], staged,
                                               expected_revisions=self._revisions, persist_table_toast=True)
        except (OSError, ValueError, SQLiteError):
            w.status_label.setText("Không lưu được xác nhận mời bàn. Hãy làm mới phiên và thử lại.")
            return
        by_id = {row.asset.asset_id: row for row in staged}
        selected = {row.asset.asset_id for item in w.grid.selectedIndexes() if (row := w.model.get(item))}
        w.model.replace([by_id.get(row.asset.asset_id, row) for row in w.model.analyses])
        w._refilter_preserving_selection(selected)
        rescued = sum(new.quality_evidence["policy_result"]["final_reason"] in
                      (TABLE_TOAST_KEEP, TABLE_TOAST_UNCERTAIN) for new in staged)
        warnings = sum(states[new.asset.asset_id] == "uncertain"
                       and new.quality_evidence["policy_result"]["final_action"] == "keep" for new in staged)
        rejected = sum(new.quality_evidence["policy_result"]["final_reason"] == TABLE_TOAST_LEAD_DEFECT for new in staged)
        w._refresh_counters(summary_note=f"Mời bàn · Giữ thêm {rescued} · Bỏ {rejected} · Chưa chắc {warnings}")
        w.otis_actions.refresh_history()

    def _finish_action(self):
        self._scope = None
        self._records = ()
        self._anchor = None
        self._revisions = {}
        if not self.window._close_pending:
            self.window.otis_actions.refresh()
