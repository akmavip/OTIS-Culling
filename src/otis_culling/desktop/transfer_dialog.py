"""CM15 native transfer preview. COPY requires explicit confirmation; MOVE disabled.

Single and dual-root COPY use immutable previews and verified journals.
Interrupted operations remain read-only until the user confirms their preview.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath
import sqlite3
from typing import Callable, Sequence

from PySide6.QtCore import Qt, QThread, Signal, Slot, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QListWidget
)

from ..core import record_outcome
from ..engine import PhotoAnalysis
from ..transfers.plan import TransferPlan, prepare_copy_plan
from ..transfers.multi_root_copy import (
    MultiRootTransferPlan, VerifiedMultiRootCopyService, prepare_dual_root_copy
)
from ..transfers.copy_transaction import CopyOutcome, VerifiedCopyService
from ..transfers.preflight import TransferPreflightError, _reject_reparse
from ..transfers.move_transaction import MoveService, MoveOutcome


# Shared native dialog colors and focus states from the approved OTIS review UI.
CULL_DIALOG_STYLE = """
QDialog, QWidget#dialogBody, QScrollArea { background:#15191f; color:#e5e7eb; }
QLabel, QCheckBox, QRadioButton { color:#c8ced8; }
QLabel#dialogTitle { padding:12px; font-size:18px; font-weight:600; color:#edf0f4; border-bottom:1px solid #303641; }
QLabel#sectionTitle { padding-top:5px; font-size:14px; font-weight:600; color:#e4e8ef; }
QLabel#rangeValue { color:#ecdcba; } QLabel#muted { color:#aab4c2; }
QLabel#pill { color:#c4cedb; background:#242a34; border-radius:4px; padding:3px 8px; }
QLabel#formError { color:#f4a5ad; background:#352128; padding:7px 18px; }
QWidget#dialogFooter { background:#171b21; border-top:1px solid #303641; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTableWidget { background:#1d222a; color:#e5e7eb;
    selection-color:#17130d; selection-background-color:#d7b66d; border:1px solid #3b4350; border-radius:5px; padding:5px; }
QComboBox QAbstractItemView { color:#e5e7eb; background:#20242c; selection-background-color:#49402b; selection-color:#f1dcae; }
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled { background:#181d24; color:#8590a0; border-color:#303640; }
QPushButton { color:#d9dfe7; background:#20242c; border:1px solid #373e49; border-radius:5px; padding:6px 9px; }
QPushButton:hover { background:#2a3039; border-color:#56606d; }
QPushButton:checked { background:#30291b; border-color:#75603a; color:#efcf8f; }
QWidget#presetBox { background:#20242c; border-radius:5px; }
QPushButton#preset { padding:4px 3px; font-size:11px; border-color:transparent; }
QPushButton#preset:checked { border-color:#75603a; }
QPushButton#preset:focus { border-color:#e1bd75; }
QPushButton#primary { color:#201a0d; background:#d7b66d; border-color:#d7b66d; font-weight:600; }
QPushButton#primary:hover { background:#e5c788; }
QPushButton:disabled, QPushButton#primary:disabled { color:#858b96; background:#252a31; border-color:#343a43; }
QPushButton:focus, QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus,
QCheckBox:focus, QRadioButton:focus { border:1px solid #e1bd75; }
QScrollBar:vertical { background:#15191f; border:0; width:9px; margin:2px 0; }
QScrollBar::handle:vertical { background:#48515e; min-height:25px; border-radius:4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background:transparent; }
QSlider { background:transparent; min-height:18px; border:0; }
QSlider::groove:horizontal { height:4px; border-radius:2px; background:#3b424e; }
QSlider::sub-page:horizontal { border-radius:2px; background:#d7b66d; }
QSlider::handle:horizontal { width:14px; margin:-5px 0; background:#dcbb75; border-radius:7px; }
QSlider::handle:horizontal:focus { background:#ffe0a0; border:1px solid #f0e9d8; }
QHeaderView::section { background:#232932; color:#bdc7d4; border:0; padding:5px; text-align:left; }
QTableWidget { gridline-color:#333a44; }
"""


def validate_output_name(name: str) -> str:
    """Require a single ordinary Windows directory component, also on test hosts."""
    windows_name = PureWindowsPath(name)
    if (not name or name in (".", "..") or name.endswith((" ", "."))
            or any(c in '/\\:*?"<>|' or ord(c) < 32 for c in name)
            or windows_name.is_reserved() or len(name.encode("utf-16-le")) > 510):
        raise TransferPreflightError("INVALID_OUTPUT_TEMPLATE")
    return name


def render_output_name(template: str, source_name: str) -> str:
    """Resolve the configured source-name and Vietnam-calendar date tokens."""
    if not source_name or not isinstance(template, str) or "{tên gốc}" not in template or ".." in template:
        raise TransferPreflightError("INVALID_OUTPUT_TEMPLATE")
    literal = template.replace("{tên gốc}", "").replace("{ngày}", "")
    if "{" in literal or "}" in literal:
        raise TransferPreflightError("INVALID_OUTPUT_TEMPLATE")
    date = datetime.now(timezone(timedelta(hours=7))).strftime("%d.%m.%Y")
    return validate_output_name(template.replace("{ngày}", date).replace("{tên gốc}", source_name))


class _ResultWorker(QThread):
    completed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.outcome = None
        # Enable dialog controls only after the native thread has returned.
        self.finished.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    @Slot()
    def _deliver(self):
        self.completed.emit(self.outcome)


class CopyWorker(_ResultWorker):
    def __init__(self, plan: TransferPlan | MultiRootTransferPlan,
                 journal_root: Path, parent=None):
        super().__init__(parent)
        self.plan = plan
        self.journal_root = journal_root

    def run(self):
        try:
            service = (VerifiedMultiRootCopyService if isinstance(self.plan, MultiRootTransferPlan)
                       else VerifiedCopyService)
            self.outcome = service(self.journal_root).commit(self.plan)
        except Exception as exc:
            self.outcome = CopyOutcome(self.plan.tx_id, "PARTIAL", (),
                                       type(exc).__name__ + ":" + str(exc))


RECOVERY_STATES = frozenset({
    "COPY_INTERRUPTED", "INTERRUPTED", "DEGRADED_RESTORE_ONLY",
    "ROLLBACK_PENDING", "MOVE_COMMITTED", "CONFLICT_NEEDS_USER",
    "LEGACY_REVIEW_REQUIRED",
})
RESUMABLE_STATES = RECOVERY_STATES - {
    "MOVE_COMMITTED", "CONFLICT_NEEDS_USER", "LEGACY_REVIEW_REQUIRED",
}


def has_recovery_transactions(journal_root: Path) -> bool:
    service = MoveService(journal_root, journal_root.parent / "transfer_vault")
    return any(state in RECOVERY_STATES for _, state in service.inventory().values())


def bind_decisions(plan, selected, run_id=None):
    evidence = {}
    decisions = []
    for record in selected:
        decision = record.decision
        decisions.append((record.asset.asset_id, decision.revision, decision.group_id,
                          record_outcome(record)))
        snapshot = getattr(record, "source_fingerprints", None)
        if not snapshot:
            raise TransferPreflightError("SOURCE_EVIDENCE_MISSING_REANALYZE")
        for path, value in snapshot.items():
            if path in evidence and evidence[path] != value:
                raise TransferPreflightError("SOURCE_EVIDENCE_CONFLICT")
            evidence[path] = value
    if set(evidence) != {str(m.source_path) for m in plan.members}:
        raise TransferPreflightError("FAMILY_CHANGED_REANALYZE")
    for member in plan.members:
        expected = evidence[str(member.source_path)]
        if not isinstance(expected, dict) or (
            expected.get("size_bytes"), expected.get("mtime_ns"), expected.get("sha256")
        ) != (member.size_bytes, member.mtime_ns, member.sha256_hex):
            raise TransferPreflightError("SOURCE_CHANGED_REANALYZE")
    binding = tuple(sorted(decisions, key=lambda item: item[0]))
    if isinstance(plan, MultiRootTransferPlan):
        plan = replace(plan, plans=tuple(replace(p, decisions=binding, run_id=run_id) for p in plan.plans))
    return replace(plan, decisions=binding, run_id=run_id)


def transfer_mode_for_new_job(stored_mode: str) -> str:
    """Only COPY is enabled for new work, including with saved MOVE settings."""
    return "COPY"


def prepare_transfer_plan_for_new_job(source_root, raw_root, destination, selected, *,
                                      stored_mode, expected_keep, run_id=None):
    mode = transfer_mode_for_new_job(stored_mode)
    if raw_root is not None and raw_root.resolve(strict=False) != source_root.resolve(strict=False):
        plan = prepare_dual_root_copy(source_root, raw_root, destination, selected, expected_keep=expected_keep)
    else:
        rels = []
        canonical_root = source_root.resolve(strict=True)
        for record in selected:
            for member in (record.asset.path, *record.asset.companions):
                path = Path(member)
                _reject_reparse(path)
                physical = path.resolve(strict=True)
                if not physical.is_relative_to(canonical_root):
                    raise TransferPreflightError("CROSS_ROOT_FAMILY_NOT_SCOPED")
                rels.append(physical.relative_to(canonical_root).as_posix())
        plan = prepare_copy_plan(source_root, destination, rels)
    if plan.mode != mode:
        raise TransferPreflightError("TRANSFER_MODE_UNAVAILABLE")
    if not plan.members:
        raise TransferPreflightError("EMPTY_TRANSFER_SELECTION")
    return bind_decisions(plan, selected, run_id)


class RecoveryWorker(_ResultWorker):
    def __init__(self, service, plan, resume, parent=None):
        super().__init__(parent)
        self.service = service
        self.plan = plan
        self.resume = resume

    def run(self):
        try:
            if self.resume:
                self.outcome = self.service.recover_one(
                    self.plan.tx_id, confirmation_id=self.plan.tx_id, expected_plan=self.plan)
            else:
                self.outcome = self.service.rollback(self.plan, confirmation_id=self.plan.tx_id)
        except Exception as exc:
            self.outcome = MoveOutcome("CONFLICT_NEEDS_USER",
                                       type(exc).__name__ + ":" + str(exc), self.plan.tx_id)


class TransferPlanDialog(QDialog):
    """Immutable preview must be recomputed after mode/destination changes."""

    def __init__(self, *, source_root: Path | None, records: Sequence[PhotoAnalysis],
                 app_data_dir: Path, raw_root: Path | None = None, run_id: str | None = None,
                 records_provider: Callable | None = None, settings=None, parent=None,
                 return_album: tuple[Path, Path | None] | None = None,
                 task_manager=None, keep_excluded_keys=(), expected_keep_ids=None,
                 keep_scope_validator=None):
        super().__init__(parent)
        self.source_root=Path(source_root) if source_root is not None else None
        self.raw_root=Path(raw_root) if raw_root is not None else None
        self.display_source = (self.raw_root or self.source_root
                               if settings is not None and settings.source_mode == "RAW_ONLY"
                               else self.source_root)
        self.return_album = return_album
        self.task_manager = task_manager
        self._recovery_reservation = None
        self.records=list(records)
        self.records_provider = records_provider
        self.keep_excluded_keys = frozenset(keep_excluded_keys)
        self.expected_keep_ids = (None if expected_keep_ids is None else frozenset(expected_keep_ids))
        self.keep_scope_validator = keep_scope_validator
        self.run_id = run_id
        self.output_settings = settings
        self.app_data_dir=Path(app_data_dir)
        self.plan:TransferPlan|MultiRootTransferPlan|None=None
        self.transfer_result:CopyOutcome|None=None
        self._verified_destination:Path|None=None
        self.copy_worker:CopyWorker|RecoveryWorker|None=None
        self._recovery_plan = None
        self.setWindowTitle("Chuyển ảnh đã chọn — xác nhận trước khi ghi file")
        self.setMinimumSize(650, 500)
        self.resize(760, 650)
        self.setStyleSheet(CULL_DIALOG_STYLE)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 12, 22, 16)
        outer.setSpacing(10)
        header = QHBoxLayout()
        self.heading = QLabel()
        self.heading.setObjectName("sectionTitle")
        header.addWidget(self.heading, 1)
        self.step_label = QLabel()
        self.step_label.setObjectName("muted")
        header.addWidget(self.step_label)
        outer.addLayout(header)

        self.configure = QWidget()
        form = QGridLayout(self.configure)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(9)
        form.setColumnStretch(0, 1)
        form.setColumnStretch(1, 1)

        self.selection_box = QComboBox()
        self.selection_box.setAccessibleName("Nhóm ảnh cần chuyển")
        self.selection_box.addItem("Ảnh đạt (KEEP)", True)
        self.selection_box.addItem("Ảnh bỏ (REJECT)", False)
        if settings is not None and getattr(settings, "transfer_target", "KEEP") == "REJECT":
            self.selection_box.setCurrentIndex(1)
        form.addWidget(QLabel("Ảnh cần chuyển"), 1, 0)
        form.addWidget(QLabel("Thao tác"), 1, 1)
        form.addWidget(self.selection_box, 2, 0)
        mode = transfer_mode_for_new_job(getattr(settings, "transfer_mode", "COPY"))
        mode_label = QLabel(f"Sao chép ({mode})")
        mode_label.setToolTip("Giữ ảnh trong thư mục nguồn.")
        form.addWidget(mode_label, 2, 1)
        form.addWidget(QLabel("Thư mục nguồn"), 3, 0, 1, 2)
        source = QLineEdit(str(self.display_source or ""))
        source.setAccessibleName("Thư mục nguồn")
        source.setReadOnly(True)
        source.setCursorPosition(0)
        form.addWidget(source, 4, 0, 1, 2)
        form.addWidget(QLabel("Lưu vào thư mục"), 5, 0, 1, 2)
        self.destination_edit = QLineEdit()
        self.destination_edit.setAccessibleName("Thư mục đích chuyển ảnh")
        self.destination_edit.setPlaceholderText("Chọn thư mục đích")
        if settings is not None:
            default_root = settings.destination_root or (self.display_source.parent if self.display_source else None)
            if default_root is not None:
                self.destination_edit.setText(str(default_root))
        self.browse_button = QPushButton("Chọn…")
        self.browse_button.setAccessibleName("Chọn thư mục đích")
        self.browse_button.clicked.connect(self._browse)
        line = QHBoxLayout()
        line.addWidget(self.destination_edit, 1)
        line.addWidget(self.browse_button)
        form.addLayout(line, 6, 0, 1, 2)
        self.folder_name = QLineEdit()
        self.folder_name.setAccessibleName("Tên thư mục mới")
        # With explicit output settings the destination edit is a parent. Earlier
        # callers without settings provide a complete destination in that edit.
        if settings is not None:
            form.addWidget(QLabel("Tên thư mục mới"), 7, 0, 1, 2)
            form.addWidget(self.folder_name, 8, 0, 1, 2)
        else:
            self.folder_name.setParent(self)
            self.folder_name.hide()
        self.destination_preview = QLabel()
        self.destination_preview.setTextFormat(Qt.TextFormat.PlainText)
        self.destination_preview.setObjectName("muted")
        self.destination_preview.setWordWrap(True)
        form.addWidget(self.destination_preview, 9, 0, 1, 2)
        outer.addWidget(self.configure)

        self.review_files = QPushButton()
        self.review_files.setCheckable(True)
        self.review_files.setAutoDefault(False)
        self.review_files.toggled.connect(self._show_files)
        outer.addWidget(self.review_files)
        self.file_list = QListWidget()
        self.file_list.setAccessibleName("Danh sách ảnh cần chuyển")
        self.file_list.setStyleSheet("QListWidget{background:#1b2028;color:#d9dfe7;border:1px solid #373e49;}")
        self.file_list.setMaximumHeight(140)
        self.file_list.hide()
        outer.addWidget(self.file_list)
        self.summary_label = QLabel()
        self.summary_label.setTextFormat(Qt.TextFormat.PlainText)
        self.summary_label.setWordWrap(True)
        outer.addWidget(self.summary_label)
        self.table = QTableWidget(0, 4)
        self.table.setAccessibleName("Danh sách tệp trong kế hoạch đã kiểm tra")
        self.table.setHorizontalHeaderLabels(["Tệp gốc", "Tệp đích", "Kích thước (bytes)", "SHA-256"])
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        for column, width in enumerate((216, 216, 100, 172)):
            self.table.setColumnWidth(column, width)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        outer.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.open_folder_button = QPushButton("Mở thư mục đích")
        self.open_folder_button.setEnabled(False)
        self.open_folder_button.clicked.connect(self.open_destination)
        self.back_button = QPushButton("Quay lại")
        self.back_button.clicked.connect(self.invalidate_plan)
        self.preview_button = QPushButton("Tiếp tục")
        self.preview_button.setAccessibleName("Kiểm tra và lập kế hoạch")
        self.preview_button.setObjectName("primary")
        self.preview_button.clicked.connect(self.preview_plan)
        self.confirm_button = QPushButton("Xác nhận sao chép")
        self.confirm_button.setAccessibleName("Xác nhận COPY")
        self.confirm_button.setObjectName("primary")
        self.confirm_button.setEnabled(False)
        self.confirm_button.clicked.connect(self.confirm_copy)
        self.cancel_button = QPushButton("Hủy")
        self.cancel_button.setAccessibleName("Đóng / Hủy kế hoạch")
        self.cancel_button.clicked.connect(self.reject)
        footer.addWidget(self.open_folder_button)
        footer.addWidget(self.back_button)
        footer.addStretch()
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.preview_button)
        footer.addWidget(self.confirm_button)

        self.recovery_result = None
        self.move_service = MoveService(self.app_data_dir/"transfer_journals",
                                        self.app_data_dir/"transfer_vault")
        self.recovery_selector = QComboBox()
        self.recovery_selector.setAccessibleName("Giao dịch cần khôi phục")
        self.resume_button = QPushButton("Tiếp tục khôi phục")
        self.rollback_button = QPushButton("Trả ảnh về nguồn")
        recovery_row = QHBoxLayout()
        recovery_row.addWidget(self.recovery_selector, 1)
        recovery_row.addWidget(self.resume_button)
        recovery_row.addWidget(self.rollback_button)
        outer.addLayout(recovery_row)
        self._spacer_index = outer.count()
        outer.addStretch()
        outer.addLayout(footer)
        self.destination_edit.textChanged.connect(self._configuration_changed)
        self.folder_name.textChanged.connect(self._configuration_changed)
        self.selection_box.currentIndexChanged.connect(self._target_changed)
        self.recovery_selector.currentIndexChanged.connect(self._recovery_selection)
        self.resume_button.clicked.connect(lambda: self._confirm_recovery(True))
        self.rollback_button.clicked.connect(lambda: self._confirm_recovery(False))
        self._target_changed()
        self._refresh_recovery()

    def _target_changed(self, *_args):
        keep = self.selection_box.currentData()
        self.target_label = "ảnh đạt" if keep else "ảnh bỏ"
        selection_error = None
        try:
            if keep is True and self.keep_excluded_keys:
                self._listed_records = self._selection()
            else:
                self._listed_records = [r for r in self.records if record_outcome(r) is keep]
        except (OSError, ValueError, sqlite3.Error) as exc:
            self._listed_records = []
            selection_error = str(exc)
        self.review_files.setText(f"Danh sách {self.target_label} · {len(self._listed_records)}")
        self.review_files.setChecked(False)
        if self.output_settings is not None and self.source_root is not None:
            template = (self.output_settings.output_keep_template if keep else
                        self.output_settings.output_reject_template)
            try:
                name = render_output_name(template, self.display_source.name)
            except ValueError:
                name = ""
            self.folder_name.setText(name)
        self._configuration_changed()
        if selection_error:
            self.summary_label.setText(selection_error)

    def _show_files(self, show):
        self.file_list.clear()
        if show:
            self.file_list.addItems([r.asset.relative_path for r in self._listed_records])
        self.file_list.setVisible(show)

    def _configuration_changed(self, *_args):
        self.invalidate_plan()
        if self.source_root is None:
            self.destination_preview.clear()
            return
        try:
            self.destination_preview.setText("Đường dẫn đích · " + str(self._destination()))
        except (ValueError, OSError):
            self.destination_preview.setText("Chọn thư mục đích và nhập tên thư mục hợp lệ.")

    def _show_step(self, confirm):
        configure = self.source_root is not None and not confirm
        self.configure.setVisible(configure)
        self.review_files.setVisible(configure)
        self.file_list.setVisible(configure and self.review_files.isChecked())
        self.table.setVisible(confirm)
        self.layout().setStretch(self._spacer_index, 0 if confirm else 1)
        self.preview_button.setVisible(configure)
        self.preview_button.setEnabled(configure)
        self.back_button.setVisible(confirm and self.source_root is not None)
        self.confirm_button.setVisible(confirm and self.source_root is not None)
        self.open_folder_button.setVisible(self.open_folder_button.isEnabled())
        if self.source_root is None:
            self.heading.setText("Trả ảnh đạt về chỗ cũ" if self.return_album else "Khôi phục giao dịch")
            self.step_label.setText(str(self.return_album[0]) if self.return_album else "")
        elif confirm:
            self.heading.setText("Xác nhận chuyển ảnh")
            self.step_label.setText("2 · Xác nhận")
        else:
            self.heading.setText(f"Chuyển {len(self._listed_records)} {self.target_label}")
            self.step_label.setText("1 · Thiết lập   ›   2 · Xác nhận")

    def _in_recovery_scope(self, plan, state):
        if state not in RECOVERY_STATES:
            return False
        if plan is None:
            return self.return_album is None and self.source_root is None
        partner = getattr(plan, "raw_root", None)
        if self.return_album is None:
            return self.source_root is None or (plan.source_root == self.source_root
                                                and (partner is None or partner == self.raw_root))
        primary, raw = self.return_album
        return (plan.mode == "MOVE" and state in (RESUMABLE_STATES | {"MOVE_COMMITTED"})
                and state != "COPY_INTERRUPTED" and plan.source_root == primary
                and (partner is None or partner == raw) and bool(plan.decisions)
                and all(isinstance(row, (list, tuple)) and len(row) == 4 and row[3] is True
                        for row in plan.decisions))

    def _refresh_recovery(self):
        self.recovery_selector.clear()
        inventory = self.move_service.inventory()
        for tx_id, (plan, state) in inventory.items():
            if not self._in_recovery_scope(plan, state):
                continue
            if plan is None:
                self.recovery_selector.addItem(f"{tx_id} · Cần kiểm tra nhật ký", (None, state))
            else:
                self.recovery_selector.addItem(
                    f"{state} · {plan.source_root} → {plan.dest_root} · {tx_id}", (plan, state))
        self._recovery_selection()
        if self.source_root is None and not self.recovery_selector.count():
            message = ("Không có giao dịch trả ảnh đạt đã xác minh cho thư mục này."
                       if self.return_album else "Không có giao dịch cần khôi phục.")
            if self.return_album and any(state in RECOVERY_STATES for _, state in inventory.values()):
                message += " Xem các giao dịch khác tại Khôi phục mọi giao dịch."
            self.summary_label.setText(message)

    def _populate_plan_table(self, plan):
        self.table.setRowCount(len(plan.members))
        for row, member in enumerate(plan.members):
            for column, value in enumerate((
                str(member.source_path), str(member.destination_path),
                str(member.size_bytes), member.sha256_hex,
            )):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(row, column, item)

    def _show_recovery_preview(self, plan, state):
        self.plan = None
        self.confirm_button.setEnabled(False)
        self._show_step(True)
        self._populate_plan_table(plan)
        if state == "COPY_INTERRUPTED":
            action = "Thử lại COPY; giữ nguyên ảnh nguồn và xác minh các bản đã chép."
        elif state == "DEGRADED_RESTORE_ONLY":
            action = "Khôi phục ảnh nguồn từ bản dự phòng đã xác minh; giữ nguyên bản đích và nhật ký lỗi."
        elif state in ("MOVE_COMMITTED", "ROLLBACK_PENDING"):
            action = "Trả về chỗ cũ; chỉ xóa bản đích sau khi xác minh đủ ảnh nguồn."
        else:
            action = "Khôi phục ảnh nguồn còn thiếu; giữ nguyên bản đích."
        self.summary_label.setText(
            f"{len(plan.members)} tệp · {sum(m.size_bytes for m in plan.members)} bytes. "
            + action + " Chưa thực hiện thao tác; cần xác nhận."
        )

    def _recovery_selection(self, *_):
        current = self.recovery_selector.currentData()
        busy = self.copy_worker is not None and self.copy_worker.isRunning()
        plan, state = current if current else (None, None)
        self.resume_button.setText("Thử lại COPY" if state == "COPY_INTERRUPTED"
                                   else "Khôi phục ảnh nguồn")
        self.rollback_button.setText("Trả về chỗ cũ")
        self.resume_button.setEnabled(bool(plan and state in RESUMABLE_STATES and not busy))
        self.rollback_button.setEnabled(bool(plan and state == "MOVE_COMMITTED" and not busy))
        for widget in (self.recovery_selector, self.resume_button, self.rollback_button):
            widget.setVisible(bool(current))
        if plan is not None and not busy:
            self._show_recovery_preview(plan, state)
        elif current and plan is None:
            self.invalidate_plan()
            self.summary_label.setText(
                "Nhật ký không đủ để xác minh kế hoạch. Giữ nguyên các tệp; cần kiểm tra giao dịch."
            )

    def _set_transfer_busy(self, busy):
        for widget in (self.destination_edit, self.selection_box, self.browse_button,
                       self.folder_name, self.back_button,
                       self.cancel_button, self.recovery_selector):
            widget.setEnabled(not busy)
        self.preview_button.setEnabled(not busy and self.source_root is not None)
        self.resume_button.setEnabled(False)
        self.rollback_button.setEnabled(False)
        if not busy:
            self._recovery_selection()

    def _confirm_recovery(self, resume):
        current = self.recovery_selector.currentData()
        if not current or self.copy_worker is not None and self.copy_worker.isRunning():
            return False
        plan, state = current
        if plan is None or not self._in_recovery_scope(plan, state) or (resume and state not in RESUMABLE_STATES) or (
                not resume and state != "MOVE_COMMITTED"):
            return False
        self._show_recovery_preview(plan, state)
        if state == "COPY_INTERRUPTED":
            title = "Xác nhận thử lại COPY"
            message = (f"Sao chép tiếp {len(plan.members)} tệp trong kế hoạch đến {plan.dest_root}. "
                       "Các bản đã chép sẽ được xác minh. Không xóa ảnh nguồn.")
        else:
            title = "Trả về chỗ cũ" if not resume or state == "ROLLBACK_PENDING" else "Khôi phục ảnh nguồn"
            cleanup = not resume or state == "ROLLBACK_PENDING"
            message = (f"Khôi phục {len(plan.members)} tệp về {plan.source_root}."
                       + (f" Xóa bản đã xác minh tại {plan.dest_root} sau khi kiểm tra đủ bộ ảnh gốc."
                          if cleanup else f" Giữ bản đã công bố tại {plan.dest_root}."))
        answer = QMessageBox.question(
            self, title, message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return False
        if self.move_service.inventory().get(plan.tx_id) != (plan, state):
            self._refresh_recovery()
            self.summary_label.setText("Giao dịch đã thay đổi. Hãy xem lại kế hoạch trước khi xác nhận.")
            return False
        if self.task_manager is not None:
            reservation = "recovery-" + plan.tx_id
            if not self.task_manager.reserve_recovery(reservation, plan):
                self.summary_label.setText("Đang có tác vụ xung đột với nguồn hoặc thư mục đích.")
                return False
            self._recovery_reservation = reservation
        self.plan = None
        self.confirm_button.setEnabled(False)
        self.recovery_result = None
        self._recovery_plan = plan
        self._set_transfer_busy(True)
        try:
            self.copy_worker = RecoveryWorker(self.move_service, plan, resume, self)
            self.copy_worker.completed.connect(self._recovery_done)
            self.copy_worker.finished.connect(self._recovery_finished, Qt.ConnectionType.QueuedConnection)
            self.copy_worker.start()
        except Exception as exc:
            if self.copy_worker is None or not self.copy_worker.isRunning():
                self._release_recovery()
                self._set_transfer_busy(False)
                self.summary_label.setText(str(exc))
                return False
            raise
        self.summary_label.setText("Đang xác minh và khôi phục giao dịch…")
        return True

    def _release_recovery(self):
        if self._recovery_reservation is not None:
            self.task_manager.release_recovery(self._recovery_reservation)
            self._recovery_reservation = None

    @Slot()
    def _recovery_finished(self):
        if self.sender() is self.copy_worker and not self.copy_worker.isRunning():
            self._release_recovery()

    @Slot(object)
    def _recovery_done(self, outcome):
        self.recovery_result = outcome
        if isinstance(outcome, CopyOutcome) and outcome.status == "COMMITTED":
            self.transfer_result = outcome
            self._verified_destination = self._recovery_plan.dest_root
            self.open_folder_button.setEnabled(self._verified_destination.is_dir())
        self._set_transfer_busy(False)
        self._refresh_recovery()
        self.open_folder_button.setVisible(self.open_folder_button.isEnabled())
        self.summary_label.setText(f"{outcome.status} · {outcome.diagnostic or ''}")

    def _browse(self):
        directory=QFileDialog.getExistingDirectory(
            self, "Chọn thư mục đích", self.destination_edit.text().strip() or str(Path.home())
        )
        if directory:
            self.destination_edit.setText(directory)

    def invalidate_plan(self, *_args):
        self.plan=None
        self.confirm_button.setEnabled(False)
        self.table.setRowCount(0)
        self._show_step(False)
        self.summary_label.clear()

    def _selection(self):
        records = self.records_provider() if self.records_provider is not None else self.records
        expected_keep = self.selection_box.currentData()
        from .review_filters import select_export_records
        if expected_keep is True and self.keep_excluded_keys and self.keep_scope_validator is not None:
            self.keep_scope_validator(records)
        return select_export_records(records, keep=expected_keep, excluded_keys=self.keep_excluded_keys,
                                     expected_keep_ids=self.expected_keep_ids)

    def _destination(self):
        base = Path(self.destination_edit.text().strip())
        if not base.is_absolute():
            raise TransferPreflightError("DESTINATION_ABSOLUTE_REQUIRED")
        if self.output_settings is None:
            return base
        return base / validate_output_name(self.folder_name.text())

    def preview_plan(self) -> bool:
        if self.copy_worker is not None and self.copy_worker.isRunning():
            self.summary_label.setText("Đang sao chép và xác minh tệp.")
            return False
        self.invalidate_plan()
        if self.source_root is None:
            return False
        try:
            selected = self._selection()
            if not selected:
                self.summary_label.setText(f"Không có ảnh thuộc nhóm {self.selection_box.currentText()}.")
                return False
            plan = prepare_transfer_plan_for_new_job(
                self.source_root, self.raw_root, self._destination(), selected,
                stored_mode=getattr(self.output_settings, "transfer_mode", "COPY"),
                expected_keep=self.selection_box.currentData(), run_id=self.run_id,
            )
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.summary_label.setText("Không thể lập kế hoạch: "+str(exc))
            return False
        self.plan=plan
        self._show_step(True)
        self._populate_plan_table(plan)
        self.summary_label.setText(
            f"Sao chép {len(selected)} {self.target_label} ({len(plan.members)} tệp, "
            f"{sum(item.size_bytes for item in plan.members)} bytes).\n"
            f"Nguồn · {self.display_source}\nĐích · {plan.dest_root}"
        )
        self.confirm_button.setEnabled(True)
        return True

    def _decision_matches(self, plan):
        try:
            if (self.plan is not plan or self._destination().resolve(strict=False) != plan.dest_root
                    or bind_decisions(plan, self._selection(), self.run_id) != plan):
                raise TransferPreflightError("DECISION_REVISION_CHANGED")
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.invalidate_plan()
            self.summary_label.setText("Cần lập lại kế hoạch: " + str(exc))
            return False
        return True

    def confirm_copy(self) -> bool:
        plan=self.plan
        mode = transfer_mode_for_new_job(getattr(self.output_settings, "transfer_mode", "COPY"))
        if plan is None or plan.mode != mode:
            return False
        if self.copy_worker is not None and self.copy_worker.isRunning():
            return False
        if not self._decision_matches(plan):
            return False
        logical = (f"{len(self.expected_keep_ids)} ảnh · "
                   if self.selection_box.currentData() is True and self.keep_excluded_keys
                   and self.expected_keep_ids is not None else "")
        answer=QMessageBox.question(
            self,"Xác nhận COPY",
            f"{self.selection_box.currentText()}: sao chép {logical}{len(plan.members)} tệp tới "
            f"{plan.dest_root} sau khi xác minh SHA-256? "
            "Ảnh gốc sẽ không bị xóa. Nếu lỗi, kiểm tra journal trước khi thử lại.",
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if answer!=QMessageBox.StandardButton.Yes or not self._decision_matches(plan):
            return False
        if self.task_manager is not None:
            job = self.task_manager.submit_copy(plan, self.app_data_dir / "transfer_journals",
                                                run_id=self.run_id)
            if job is None:
                self.summary_label.setText("Đang có tác vụ xung đột với nguồn hoặc thư mục đích.")
                return False
            self.plan = None
            self.accept()
            return True
        self.confirm_button.setEnabled(False)
        self._set_transfer_busy(True)
        self.summary_label.setText("Đang sao chép và xác minh SHA-256…")
        self.transfer_result=None
        self._verified_destination=None
        self.open_folder_button.setEnabled(False)
        self.copy_worker=CopyWorker(plan,self.app_data_dir/"transfer_journals",self)
        self.copy_worker.completed.connect(self._copy_done)
        self.copy_worker.start()
        return True

    def open_destination(self) -> bool:
        """Only open the directory verified by a committed COPY transaction."""
        folder=self._verified_destination
        if (self.transfer_result is None or
            self.transfer_result.status!="COMMITTED" or
            folder is None or not folder.is_dir()):
            return False
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))

    @Slot(object)
    def _copy_done(self, outcome:CopyOutcome):
        self.transfer_result=outcome
        self._verified_destination=(
            self.plan.dest_root if outcome.status=="COMMITTED" and self.plan else None
        )
        self.open_folder_button.setEnabled(
            self._verified_destination is not None and
            self._verified_destination.is_dir()
        )
        self.summary_label.setText(
            f"COPY: {outcome.status}. Số tệp đã công bố: {len(outcome.copied)}. "
            f"{outcome.diagnostic or ''}"
        )
        self.plan=None
        self.confirm_button.setEnabled(False)
        self._set_transfer_busy(False)
        self._refresh_recovery()
        self.open_folder_button.setVisible(self.open_folder_button.isEnabled())

    def closeEvent(self,event):
        if self._recovery_reservation is not None or (self.copy_worker is not None and self.copy_worker.isRunning()):
            event.ignore()
            self.summary_label.setText(
                "COPY đang chạy, cần hoàn tất hoặc dừng ở điểm an toàn."
            )
            return
        super().closeEvent(event)

    def reject(self):
        if self._recovery_reservation is not None or (self.copy_worker is not None and self.copy_worker.isRunning()):
            return
        self.plan=None
        super().reject()
