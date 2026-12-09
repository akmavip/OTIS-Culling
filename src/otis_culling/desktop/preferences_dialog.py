"""Inspect and explicitly reset reversible project-local review statistics."""
from __future__ import annotations
from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QMessageBox


class PreferencesDialog(QDialog):
    def __init__(self, catalog, run_id: str, parent=None):
        super().__init__(parent)
        self.catalog, self.run_id = catalog, run_id
        self.setWindowTitle("Lựa chọn đã duyệt của dự án")
        self.resize(520, 260)
        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        note = QLabel(
            "Chỉ lưu thống kê từ các lựa chọn thủ công đã xác nhận. "
            "Các thống kê này chưa tự thay đổi thứ hạng hay loại ảnh.")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.studio = None
        service = catalog.preferences.studio
        if service.settings(run_id).get("workflow_version", 2) >= 3:
            from .studio_preferences import StudioPanel
            self.setWindowTitle("Gu của studio")
            self.resize(740, 640)
            note.hide()
            self.summary.hide()
            self.studio = StudioPanel(catalog, run_id, self)
            layout.addWidget(self.studio, 1)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        controls = QHBoxLayout()
        self.reset_button = QPushButton("Đặt lại dữ liệu học")
        self.reset_button.setAccessibleName("Đặt lại dữ liệu học của dự án")
        self.reset_button.clicked.connect(self.reset_profile)
        controls.addWidget(self.reset_button)
        controls.addStretch()
        close = QPushButton("Đóng")
        close.clicked.connect(self.accept)
        controls.addWidget(close)
        layout.addLayout(controls)
        if self.studio:
            self.reset_button.setText("Quên hồ sơ gu trên máy")
            self.reset_button.setAccessibleName(self.reset_button.text())
        self.refresh()

    def refresh(self):
        profile = self.catalog.preferences.get_for_run(self.run_id)
        self.summary.setText(
            f"Đã duyệt {profile.reviewed_count} ảnh · Giữ {profile.kept} · Bỏ {profile.rejected}"
            if profile is not None else "Chưa có lựa chọn đã lưu để tổng hợp.")
        self.reset_button.setEnabled(self.studio is not None or profile is not None)

    def reset_profile(self):
        answer = QMessageBox.question(
            self, "Đặt lại dữ liệu học",
            ("Quên các quyết định học gu, cặp ảnh, tên buổi và thể loại của tất cả buổi chụp trên máy?"
             if self.studio else "Xóa thống kê lựa chọn đã học của dự án này? "
             "Quyết định duyệt và lịch sử Hoàn tác vẫn được giữ."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            if self.studio:
                self.studio.service.reset()
                self.studio.shoot.clear()
                self.studio.refresh()
            else:
                self.catalog.preferences.reset_for_run(self.run_id)
        except Exception:
            self.error.setText("Chưa đặt lại được dữ liệu. Hãy kiểm tra ổ đĩa và thử lại.")
            self.error.show()
            return
        self.error.hide()
        self.refresh()
