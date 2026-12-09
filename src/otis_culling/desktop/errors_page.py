"""CM13 native error inspection; local-only redacted report, optional user retry."""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Callable
from PySide6.QtWidgets import (
    QDialog,QFileDialog,QHBoxLayout,QLabel,QPushButton,QTextEdit,QVBoxLayout
)

from ..diagnostics.reports import DiagnosticService


class ErrorDialog(QDialog):
    def __init__(self, *, code:str, message:str, details:dict,
                 app_data_dir:Path, on_retry:Callable|None=None,
                 parent=None):
        super().__init__(parent)
        self.code=code
        self.message=message
        self.details=dict(details)
        self.app_data_dir=Path(app_data_dir)
        self.on_retry=on_retry
        self.setWindowTitle("Chẩn đoán lỗi")
        self.resize(680,520)
        self.setStyleSheet(
            "QDialog {background:#14181f;color:#e9ecf4;}"
            "QTextEdit{background:#1c222a;color:#f1f3fb;}"
            "QPushButton{background:#29354a;color:#fff;padding:8px;"
            "border:1px solid #53627b;}"
        )
        layout=QVBoxLayout(self)
        self.code_label=QLabel("Mã lỗi: "+self.code)
        layout.addWidget(self.code_label)
        message_label=QLabel(message)
        message_label.setWordWrap(True)
        layout.addWidget(message_label)
        self.detail_text=QTextEdit()
        self.detail_text.setReadOnly(True)
        lines=[f"{key}: {value}" for key,value in sorted(details.items())]
        self.detail_text.setPlainText("\n".join(lines))
        layout.addWidget(self.detail_text,1)
        self.export_error = QLabel()
        self.export_error.setWordWrap(True)
        self.export_error.setVisible(False)
        layout.addWidget(self.export_error)
        controls=QHBoxLayout()
        self.retry_button=QPushButton("Thử lại")
        self.retry_button.setEnabled(on_retry is not None)
        self.retry_button.clicked.connect(self.retry)
        self.export_button=QPushButton("Lưu báo cáo lỗi")
        self.export_button.clicked.connect(self.export_report)
        self.close_button=QPushButton("Đóng")
        self.close_button.clicked.connect(self.reject)
        controls.addWidget(self.retry_button)
        controls.addWidget(self.export_button)
        controls.addStretch()
        controls.addWidget(self.close_button)
        layout.addLayout(controls)

    def retry(self):
        if self.on_retry is None:
            return
        self.on_retry()
        self.accept()

    def export_to(self, destination: Path) -> bool:
        path = Path(destination)
        service = DiagnosticService()
        export = service.export_csv if path.suffix.lower() == ".csv" else service.export_json
        trace = self.details.get("trace")
        run_id = "manual-diagnostic"
        if isinstance(trace, Mapping) and trace.get("scope") == "saved_run":
            linked_id = trace.get("run_id")
            if isinstance(linked_id, str) and linked_id.strip():
                run_id = linked_id
        try:
            export(
                path, run_id=run_id,
                details={"code": self.code, "message": self.message, **self.details},
            )
        except (OSError, ValueError):
            return False
        return True

    def export_report(self):
        target, selected_filter = QFileDialog.getSaveFileName(
            self, "Lưu báo cáo lỗi",
            str(self.app_data_dir / "culling-diagnostic"),
            "JSON (*.json);;CSV (*.csv)",
        )
        if target:
            path = Path(target)
            if not path.suffix:
                path = path.with_suffix(".csv" if selected_filter.startswith("CSV") else ".json")
            if self.export_to(path):
                self.export_error.hide()
            else:
                self.export_error.setText(
                    "Không thể lưu báo cáo. Hãy chọn tên tệp mới trong thư mục có quyền ghi."
                )
                self.export_error.show()
