"""Qt preview for combining or splitting saved photo sessions without source writes."""
from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QThread, Slot
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QHBoxLayout, QHeaderView,
    QLabel, QListWidget, QListWidgetItem, QPushButton, QTableView, QVBoxLayout,
)

from ..sources.fingerprints import FingerprintCancelled
from ..sources.multi_root import MergePlan, MultiRootService, OrganizationMode, OrganizationSession


_ISSUE_NAMES = {
    "DESTINATION_COLLISION": "Xung đột tên tệp đích",
    "DESTINATION_FILE_FOLDER_COLLISION": "Xung đột tệp và thư mục",
    "DUPLICATE_CONTENT": "Nội dung trùng",
    "REPEATED_SOURCE_FILE": "Cùng tệp trong nhiều mục đã lưu",
    "SOURCE_CHANGED": "Tệp nguồn đã thay đổi",
    "SOURCE_UNAVAILABLE": "Tệp nguồn không truy cập được",
    "EMPTY_SESSION": "Phiên không có ảnh",
}


class _PreviewTable(QAbstractTableModel):
    HEADERS = ("Phiên", "Nguồn đã lưu", "Tệp gốc", "Vị trí dự kiến")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.plan: MergePlan | None = None

    def update_plan(self, plan):
        self.beginResetModel()
        self.plan = plan
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return len(self.plan.members) if self.plan is not None and not parent.isValid() else 0

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.HEADERS[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or self.plan is None:
            return None
        member = self.plan.members[index.row()]
        if role == Qt.ItemDataRole.UserRole:
            return member.family_id
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return (
                member.run_id, member.root_id, str(member.source_path), member.destination_relative
            )[index.column()]
        return None


class _PlanWorker(QThread):
    def __init__(self, sessions, mode, parent):
        super().__init__(parent)
        self.sessions = sessions
        self.mode = mode
        self.plan = None
        self.error = None

    def run(self):
        try:
            self.plan = MultiRootService().prepare_merge_split(
                self.sessions, mode=self.mode, should_cancel=self.isInterruptionRequested
            )
        except FingerprintCancelled:
            pass
        except (OSError, ValueError) as exc:
            self.error = str(exc)


class MultiRootOrganizationDialog(QDialog):
    """A disposable plan preview. Actual transfer remains in verified COPY."""

    def __init__(self, catalog, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self._entries = {entry.run_id: entry for entry in catalog.list_runs()}
        self._worker: _PlanWorker | None = None
        self._close_pending = False
        self._discard_pending = False
        self.plan: MergePlan | None = None

        self.setWindowTitle("Gộp / tách phiên ảnh")
        self.resize(960, 625)
        layout = QVBoxLayout(self)
        self.mode = QComboBox()
        self.mode.setAccessibleName("Cách tổ chức phiên ảnh")
        for label, mode in (
            ("Gộp phiên / gom thư mục", OrganizationMode.MERGE),
            ("Tách theo phiên", OrganizationMode.SPLIT_SESSIONS),
            ("Tách JPG / RAW", OrganizationMode.SPLIT_MEDIA),
        ):
            self.mode.addItem(label, mode)
        layout.addWidget(self.mode)

        self.sessions = QListWidget()
        self.sessions.setAccessibleName("Chọn các phiên nguồn đã lưu")
        self.sessions.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.sessions.setMaximumHeight(130)
        for entry in self._entries.values():
            label = f"{entry.created_at_utc[:16]} · {entry.total} ảnh · {entry.source_root or entry.raw_root}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, entry.run_id)
            item.setToolTip("\n".join(str(root) for root in (entry.source_root, entry.raw_root) if root))
            self.sessions.addItem(item)
        layout.addWidget(self.sessions)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setAccessibleDescription("Trạng thái xem trước")
        layout.addWidget(self.summary)
        self.table = QTableView()
        self.table.setAccessibleName("Bảng tệp nguồn và vị trí dự kiến")
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table = _PreviewTable(self.table)
        self.table.setModel(self._table)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        layout.addWidget(self.table, 1)
        self.issues = QListWidget()
        self.issues.setAccessibleName("Xung đột và cảnh báo lập kế hoạch")
        self.issues.setMaximumHeight(104)
        self.issues.hide()
        layout.addWidget(self.issues)

        actions = QHBoxLayout()
        self.preview_button = QPushButton("Xem trước kế hoạch")
        self.discard_button = QPushButton("Hủy kế hoạch")
        self.close_button = QPushButton("Đóng")
        self.preview_button.clicked.connect(self.preview)
        self.discard_button.clicked.connect(self.discard)
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.preview_button)
        actions.addWidget(self.discard_button)
        actions.addStretch()
        actions.addWidget(self.close_button)
        layout.addLayout(actions)

        self.sessions.itemSelectionChanged.connect(self._inputs_changed)
        self.mode.currentIndexChanged.connect(self._inputs_changed)
        self._inputs_changed()

    def _inputs_changed(self):
        self._show_plan(None)
        if not self._entries:
            self.summary.setText("Chưa có phiên đã phân tích để tổ chức.")
        elif self.mode.currentData() == OrganizationMode.MERGE:
            self.summary.setText("Chọn ít nhất hai phiên để xem trước cách gộp.")
        else:
            self.summary.setText("Chọn các phiên để xem trước cách tách.")
        self._update_actions()

    def _update_actions(self):
        required = 2 if self.mode.currentData() == OrganizationMode.MERGE else 1
        busy = self._worker is not None
        self.preview_button.setEnabled(not busy and len(self.sessions.selectedItems()) >= required)
        self.discard_button.setEnabled(busy or self.plan is not None)
        self.sessions.setEnabled(not busy)
        self.mode.setEnabled(not busy)

    def preview(self):
        if self._worker is not None:
            return
        try:
            sessions = tuple(
                OrganizationSession.from_saved_run(
                    self._entries[item.data(Qt.ItemDataRole.UserRole)],
                    self.catalog.load_run(item.data(Qt.ItemDataRole.UserRole)),
                )
                for item in self.sessions.selectedItems()
            )
        except (OSError, ValueError) as exc:
            self.summary.setText(f"Không thể đọc phiên đã lưu · {exc}")
            return
        self._show_plan(None)
        self.summary.setText("Đang đọc dấu vân tay tệp nguồn để kiểm tra kế hoạch…")
        worker = _PlanWorker(sessions, self.mode.currentData(), self)
        worker.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self._worker = worker
        self._update_actions()
        worker.start()

    @Slot()
    def _finished(self):
        worker = self._worker
        if worker is None:
            return
        self._worker = None
        discarded, self._discard_pending = self._discard_pending, False
        if self._close_pending:
            self._close_pending = False
            worker.deleteLater()
            self.reject()
            return
        if discarded or (worker.plan is None and worker.error is None):
            self._inputs_changed()
        elif worker.error is not None:
            self.summary.setText(f"Không thể lập kế hoạch · {worker.error}")
        else:
            self._show_plan(worker.plan)
        worker.deleteLater()
        self._update_actions()

    def _show_plan(self, plan):
        self.plan = plan
        self._table.update_plan(plan)
        self.issues.clear()
        self.issues.setVisible(bool(plan and plan.issues))
        if plan is None:
            return
        for issue in plan.issues:
            text = f"{_ISSUE_NAMES.get(issue.code, issue.code)} · {issue.detail}"
            item = QListWidgetItem(text, self.issues)
            item.setToolTip(text)
        count = f"{len(plan.run_ids)} phiên · {len(plan.members)} tệp"
        if plan.blocked:
            self.summary.setText(f"{count} · Có xung đột cần xử lý. Chỉ xem trước, chưa ghi tệp.")
        else:
            self.summary.setText(f"{count} · Bản xem trước đã sẵn sàng. Ảnh và lịch sử gốc được giữ nguyên.")

    def discard(self):
        if self._worker is not None:
            # Qt can already have queued finished when the user clicks Cancel.
            self._discard_pending = True
            self._worker.requestInterruption()
            self.summary.setText("Đang hủy lập kế hoạch…")
        else:
            self._inputs_changed()

    def reject(self):
        if self._worker is not None:
            self._close_pending = True
            self._worker.requestInterruption()
            return
        super().reject()

    def closeEvent(self, event):
        if self._worker is not None:
            self.reject()
            event.ignore()
            return
        super().closeEvent(event)
