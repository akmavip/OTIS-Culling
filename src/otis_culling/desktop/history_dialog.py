"""Open, relink or forget a saved analysis without modifying its source files."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout

from ..storage.session_catalog import SessionCatalog, SessionEntry
from .background_tasks import Toast
from .detail_overlay import DetailOverlay


class HistoryList(QListWidget):
    openRequested = Signal()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self.openRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class HistoryDialog(DetailOverlay):
    def __init__(self, catalog: SessionCatalog, parent=None):
        super().__init__(parent, None)
        self.catalog = catalog
        self.selected_entry: SessionEntry | None = None
        self.setWindowTitle("Lịch sử lọc ảnh")
        self.resize(650, 500)
        self.panel.setObjectName("historyPanel")
        self.panel.setStyleSheet("""
            QWidget#historyPanel {background:#15191f; border:1px solid #444e5c; border-radius:8px;}
            QLabel {color:#e9edf6; font:700 16px 'Segoe UI';}
            QListWidget {background:#20252d; color:#f0f2f6; border:1px solid #3c4552;}
            QListWidget::item {padding:8px;}
            QListWidget::item:selected {background:#433820; color:#f2dbab;}
            QPushButton {color:#f6faf9; border:1px solid #668d7c; border-radius:5px; padding:8px 16px;
                         font:700 13px 'Segoe UI';}
            QPushButton#openHistory {background:#265941;}
            QPushButton#openHistory:hover {background:#327251;}
            QPushButton#forgetHistory {background:#78363e; border-color:#a9646d;}
            QPushButton#forgetHistory:hover {background:#8a424b;}
            QPushButton:focus {border-color:#f1d295;}
            QPushButton:disabled {background:#2a2e34; color:#a2aab7; border-color:#454c57;}
        """)
        # The scrim handles the dismissal sequence. The panel and descendants,
        # including child file pickers, stay interactive.
        self._blank.remove(self.panel)
        self.watch_background()
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.addWidget(QLabel("Lịch sử lọc ảnh"))
        self.runs_list = HistoryList()
        self.runs_list.setAccessibleName("Các phiên lọc ảnh đã lưu")
        self.runs_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.runs_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.runs_list.openRequested.connect(self.reopen_selected)
        self.runs_list.itemDoubleClicked.connect(self._reopen_clicked)
        layout.addWidget(self.runs_list, 1)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.forget_button = QPushButton("Xóa")
        self.forget_button.setObjectName("forgetHistory")
        self.forget_button.setAutoDefault(False)
        self.forget_button.setDefault(False)
        self.forget_button.clicked.connect(self.forget_selected)
        buttons.addWidget(self.forget_button)
        layout.addLayout(buttons)
        self.toast = Toast(self.panel)
        self.runs_list.currentItemChanged.connect(self._update_actions)
        self.refresh()
        self.runs_list.setFocus(Qt.FocusReason.OtherFocusReason)

    @staticmethod
    def _roots(entry):
        return (("JPG", "jpg_root", entry.source_root), ("RAW", "raw_root", entry.raw_root))

    @classmethod
    def _missing_roots(cls, entry, *, check_access=False):
        missing = []
        for role, parameter, root in cls._roots(entry):
            if root is None:
                continue
            try:
                if check_access:
                    with os.scandir(root):
                        pass
                elif not root.is_dir():
                    missing.append((role, parameter, root))
            except OSError:
                missing.append((role, parameter, root))
        return missing

    def refresh(self, run_id=None):
        self.runs_list.clear()
        selected_row = 0
        for entry in self.catalog.list_runs():
            missing = self._missing_roots(entry)
            root = entry.source_root or entry.raw_root
            shown_path = str(root) if root is not None else "Không rõ đường dẫn nguồn"
            prefix = "Thiếu nguồn · " if missing else ""
            label = (
                f"{prefix}{entry.created_at_utc[:16]} · {entry.total} ảnh · "
                f"Đạt {entry.kept} · Bỏ {entry.rejected} · Cần duyệt {entry.review_count}\n{shown_path}"
            )
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, entry.run_id)
            item.setData(Qt.ItemDataRole.UserRole + 1, str(root) if root is not None else "")
            item.setToolTip("\n".join(f"{role} · {path}" for role, _, path in self._roots(entry) if path))
            if entry.run_id == run_id:
                selected_row = self.runs_list.count()
            self.runs_list.addItem(item)
        if self.runs_list.count():
            self.runs_list.setCurrentRow(selected_row)
        self._update_actions()

    def _update_actions(self, *_):
        selected = self.runs_list.currentItem() is not None
        self.forget_button.setEnabled(selected)

    def copy_selected_path(self, item=None) -> bool:
        item = item if item is not None else self.runs_list.currentItem()
        path = item.data(Qt.ItemDataRole.UserRole + 1) if item is not None else None
        if not path:
            return False
        QGuiApplication.clipboard().setText(path)
        self.toast.show_notice("Đã sao chép đường dẫn.")
        return True

    def current_entry(self) -> SessionEntry | None:
        item = self.runs_list.currentItem()
        if item is not None:
            try:
                return self.catalog._entry(item.data(Qt.ItemDataRole.UserRole))
            except ValueError:
                pass
        return None

    def selected_missing_source(self) -> bool:
        entry = self.current_entry()
        return entry is not None and bool(self._missing_roots(entry, check_access=True))

    def _reopen_clicked(self, item):
        self.runs_list.setCurrentItem(item)
        self.reopen_selected()

    def reopen_selected(self):
        entry = self.current_entry()
        if entry is None:
            return
        missing = self._missing_roots(entry, check_access=True)
        if missing:
            if not self.relink_selected(entry, missing):
                return
            entry = self.current_entry()
            if entry is None:
                return
        self.selected_entry = entry
        self.accept()

    def relink_selected(self, entry=None, missing=None) -> bool:
        entry = entry if entry is not None else self.current_entry()
        if entry is None:
            return False
        if missing is None:
            missing = self._missing_roots(entry, check_access=True)
        if not missing:
            return False
        replacements = {}
        for role, parameter, _ in missing:
            selected = QFileDialog.getExistingDirectory(self, f"Nối lại nguồn {role}", str(Path.home()))
            if not selected:
                return False
            replacements[parameter] = Path(selected)
        try:
            current = self.catalog._entry(entry.run_id)
            if self._roots(current) != self._roots(entry):
                raise ValueError("Nguồn của phiên đã thay đổi. Hãy mở lại lịch sử.")
            self.catalog.relink(entry.run_id, **replacements)
        except (OSError, ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Không thể nối nguồn", "Không thể xác minh đường dẫn mới. " + str(exc))
            return False
        self.refresh(entry.run_id)
        return True

    def forget_selected(self):
        entry = self.current_entry()
        if entry is None:
            return
        answer = QMessageBox.question(
            self, "Xóa phiên khỏi lịch sử",
            "Xóa lịch sử phiên đã chọn? Ảnh nguồn vẫn được giữ nguyên.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.catalog.forget(entry.run_id)
            self.refresh()
