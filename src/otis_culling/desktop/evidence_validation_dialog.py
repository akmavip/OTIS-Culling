"""A modal progress surface that remains alive until its worker has stopped."""
from PySide6.QtWidgets import QDialog, QVBoxLayout, QLabel, QProgressBar, QPushButton


class EvidenceValidationDialog(QDialog):
    def __init__(self, worker, parent=None):
        super().__init__(parent)
        self.worker = worker
        self.setWindowTitle("Kiểm tra dữ liệu ảnh")
        self.setModal(True)
        self.setMinimumWidth(410)
        layout = QVBoxLayout(self)
        self.message = QLabel(
            "Đang kiểm tra ảnh nguồn và thông tin mô hình trước khi áp dụng cài đặt…")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setAccessibleName("Tiến trình kiểm tra dữ liệu ảnh")
        layout.addWidget(self.progress)
        self.cancel_button = QPushButton("Hủy")
        self.cancel_button.setAccessibleName("Hủy kiểm tra dữ liệu ảnh")
        self.cancel_button.clicked.connect(self.request_cancel)
        layout.addWidget(self.cancel_button)

    def request_cancel(self):
        self.worker.cancel()
        self.message.setText("Đang dừng kiểm tra…")
        self.cancel_button.setEnabled(False)

    def reject(self):
        # Esc, close and Cancel request interruption. Terminal worker signals
        # close this dialog; no QWidget or QThread is destroyed while running.
        self.request_cancel()
