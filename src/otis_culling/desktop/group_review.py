"""CM11 duplicate-group review: show rank, quota, manual choice, durable undo."""
from __future__ import annotations

from typing import Callable, Sequence
from math import isfinite
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QDialog,QHBoxLayout,QLabel,QListWidget,QListWidgetItem,QPushButton,QSpinBox,
    QComboBox,QVBoxLayout
)
from ..core import needs_review
from ..engine import PhotoAnalysis
from .issue_presentation import displayed_outcome, decision_label


class GroupReviewDialog(QDialog):
    def __init__(self, records:Sequence[PhotoAnalysis], *,
                 group_id:str, keep_percent:int=30, keep_count:int=3,
                 keep_policy: str = "PERCENT",
                 current_records: Callable[[], Sequence[PhotoAnalysis]] | None = None,
                 on_set_decision:Callable[[str,bool],None]|None=None,
                 on_undo:Callable[[],None]|None=None,
                 on_redo:Callable[[],None]|None=None,
                 on_quota:Callable[[str,int,int],None]|None=None,
                 parent=None):
        super().__init__(parent)
        self.group_id=group_id
        self.records = self._group_records(records)
        self.current_records = current_records
        if not self.records:
            raise ValueError("GROUP_NOT_FOUND")
        self.on_set_decision=on_set_decision
        self.on_undo=on_undo
        self.on_redo=on_redo
        self.on_quota=on_quota
        self.setWindowTitle("Đánh giá nhóm ảnh gần giống")
        self.resize(760,530)
        self.setStyleSheet(
            "QDialog{background:#111419;color:#f3f4fa;}"
            "QListWidget,QSpinBox,QComboBox {background:#1f242d;color:#f1f4fc;}"
            "QPushButton{background:#2c3650;color:white;padding:8px;"
            "border:1px solid #536382;border-radius:5px;}"
        )
        layout=QVBoxLayout(self)
        layout.addWidget(QLabel(f"Nhóm: {group_id}"))
        self.summary_label = QLabel()
        layout.addWidget(self.summary_label)
        toolbar=QHBoxLayout()
        self.quota_type=QComboBox()
        self.quota_type.addItems(["PERCENT","COUNT"])
        self.quota_type.setCurrentText(keep_policy)
        self.keep_percent=QSpinBox()
        self.keep_percent.setRange(10,100)
        self.keep_percent.setSingleStep(10)
        self.keep_percent.setValue(keep_percent)
        self.keep_count=QSpinBox()
        self.keep_count.setRange(1,10)
        self.keep_count.setValue(keep_count)
        for widget in (QLabel("Kiểu giữ"),self.quota_type,
                       QLabel("Giữ %"),self.keep_percent,
                       QLabel("Giữ N"),self.keep_count):
            toolbar.addWidget(widget)
        layout.addLayout(toolbar)
        self.apply_quota_button=QPushButton("Áp dụng hạn mức")
        self.apply_quota_button.clicked.connect(self.apply_quota)
        layout.addWidget(self.apply_quota_button)
        self.validation_label = QLabel()
        self.validation_label.setWordWrap(True)
        self.validation_label.setStyleSheet("color:#ffcf7d;")
        layout.addWidget(self.validation_label)
        self.members_list=QListWidget()
        self.members_list.setIconSize(QSize(112, 84))
        self.members_list.setWordWrap(True)
        self._refresh()
        layout.addWidget(self.members_list,1)
        actions=QHBoxLayout()
        self.keep_button=QPushButton("Giữ đã chọn")
        self.reject_button=QPushButton("Bỏ đã chọn")
        self.undo_button=QPushButton("Hoàn tác")
        self.redo_button=QPushButton("Làm lại")
        self.close_button=QPushButton("Đóng")
        self.keep_button.clicked.connect(self.set_keep)
        self.reject_button.clicked.connect(self.set_reject)
        self.undo_button.clicked.connect(self.undo)
        self.redo_button.clicked.connect(self.redo)
        self.close_button.clicked.connect(self.reject)
        for button in (self.keep_button,self.reject_button,
                       self.undo_button,self.redo_button,self.close_button):
            actions.addWidget(button)
        layout.addLayout(actions)

    def apply_quota(self):
        active_input = (self.keep_percent if self.quota_type.currentText() == "PERCENT"
                        else self.keep_count)
        if not active_input.hasAcceptableInput():
            self.validation_label.setText("Nhập số hợp lệ trong phạm vi của hạn mức trước khi áp dụng.")
            active_input.setFocus()
            return
        self.validation_label.clear()
        if self.on_quota is not None:
            self.on_quota(
                self.quota_type.currentText(),
                self.keep_count.value(),
                self.keep_percent.value(),
            )
            self._refresh()

    def _set(self,value:bool):
        index=self.members_list.currentRow()
        if index<0:
            return
        rec=self.records[index]
        if rec.status!="OK":
            return
        if self.on_set_decision is not None:
            self.on_set_decision(rec.asset.asset_id,value)
        else:
            rec.decision.set_manual(value)
        self._refresh()

    def _group_records(self, records: Sequence[PhotoAnalysis]) -> list[PhotoAnalysis]:
        return sorted(
            (record for record in records if record.decision.group_id == self.group_id),
            key=lambda record: (record.decision.machine_rank or 10000, record.asset.asset_id),
        )

    def _refresh(self):
        current = self.members_list.currentRow()
        selected_id = self.records[current].asset.asset_id if current >= 0 else None
        if self.current_records is not None:
            self.records = self._group_records(self.current_records())
        self.summary_label.setText(f"{len(self.records)} ảnh có cùng nhóm")
        self.members_list.clear()
        selected_row = 0
        for row, record in enumerate(self.records):
            rank = record.decision.machine_rank
            rank_label = "Chưa xếp hạng"
            if rank is not None:
                rank_label = f"Hạng #{rank}" if needs_review(record) else f"Máy chọn #{rank}"
            decision = "Giữ" if displayed_outcome(record) is True else decision_label(record)
            score = record.sharpness
            measured = score is not None and isfinite(score) and score >= 0
            metric = (f"Độ nét (phương sai Laplacian): {score:.6g}"
                      if measured else "Độ nét (phương sai Laplacian): chưa có số đo")
            if rank is None:
                reason = "Chưa có xếp hạng; cần xem lại."
            else:
                suggestion = "Giữ" if record.decision.auto_keep else "Bỏ"
                reason = ("Thứ tự theo độ nét đo được và hạn mức của nhóm; "
                          f"đề xuất máy: {suggestion}.")
            evidence = record.quality_evidence.get("group_rank", {})
            if evidence.get("metric") == "FACE":
                reason = (f"Độ nét vùng mặt chủ thể {evidence['sharpness']:.3g}. "
                          f"Hạn mức nhóm đề xuất {'giữ' if record.decision.auto_keep else 'bỏ'}.")
            if needs_review(record):
                reason = "Cần duyệt dấu hiệu trước khi quyết định giữ hoặc bỏ."
            if evidence.get("closed"):
                reason += f" Có {evidence['closed']} khuôn mặt chủ thể có dấu hiệu nhắm mắt."
            if evidence.get("close_alternative"):
                reason += " Độ nét gần ảnh đứng đầu. Nên so hai tấm để chọn biểu cảm."
            if record.decision.override is not None:
                manual = "Giữ" if record.decision.override else "Bỏ"
                reason += f" Lựa chọn thủ công: {manual}, ưu tiên hơn đề xuất máy."
            other_issues = sorted(record.decision.issues - {"DUPLICATE"})
            if other_issues:
                reason += " Cảnh báo: " + ", ".join(other_issues) + "."
            preview = QPixmap()
            if record.thumbnail_png:
                preview.loadFromData(record.thumbnail_png, "PNG")
            if preview.isNull():
                reason += " Chưa có ảnh xem trước."
            item = QListWidgetItem(
                f"{rank_label} | {record.asset.path.name}\n{metric}\n{reason} | {decision}")
            item.setToolTip(item.text())
            if not preview.isNull():
                item.setIcon(QIcon(preview.scaled(
                    self.members_list.iconSize(), Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)))
            self.members_list.addItem(item)
            if record.asset.asset_id == selected_id:
                selected_row = row
        if self.records:
            self.members_list.setCurrentRow(selected_row)

    def set_keep(self):
        self._set(True)

    def set_reject(self):
        self._set(False)

    def undo(self):
        if self.on_undo:
            self.on_undo()
        self._refresh()

    def redo(self):
        if self.on_redo:
            self.on_redo()
        self._refresh()
