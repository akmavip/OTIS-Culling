"""Screen-reader names, keyboard focus indicators and Windows contrast preference."""
import sys

from PySide6.QtCore import QObject
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QComboBox,
    QLabel, QLineEdit, QSlider,
)

from .theme import ThemeTokens


def windows_high_contrast():
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class HighContrast(ctypes.Structure):
        _fields_ = [("size", wintypes.UINT), ("flags", wintypes.DWORD),
                    ("default_scheme", wintypes.LPWSTR)]

    state = HighContrast()
    state.size = ctypes.sizeof(state)
    success = ctypes.windll.user32.SystemParametersInfoW(
        0x0042, state.size, ctypes.byref(state), 0
    )
    return bool(success and state.flags & 1)


def configure_review_accessibility(window, high_contrast=None):
    labels = {
        window.tree: "Thư mục nguồn", window.grid: "Danh sách ảnh để duyệt",
        window.path_entry: "Đường dẫn thư mục ảnh", window.mode: "Chế độ nguồn JPG và RAW",
        window.thumb_slider: "Kích thước ảnh thu nhỏ", window.progress_bar: "Tiến độ phân tích",
    }
    for widget, name in labels.items():
        widget.setAccessibleName(name)
    window.grid.setAccessibleDescription(
        "Phím mũi tên chuyển ảnh. Enter mở ảnh. Phím cách đổi quyết định giữ. "
        "Phím Menu hoặc Shift+F10 mở thao tác nhóm và bằng chứng lỗi."
    )
    window.tree.setAccessibleDescription("Dùng phím mũi tên chọn thư mục, Enter để mở.")
    window.status_label.setAccessibleDescription("Trạng thái xử lý ảnh")
    window.phase_label.setAccessibleDescription("Giai đoạn phân tích")
    enabled = windows_high_contrast() if high_contrast is None else high_contrast
    palette = ThemeTokens.high_contrast() if enabled else ThemeTokens.dark()
    window.grid.setProperty("highContrastReview", enabled)
    for widget in window.findChildren(QAbstractButton):
        if not widget.accessibleName() and widget.text():
            widget.setAccessibleName(widget.text())
    focusable = (QAbstractButton, QAbstractItemView, QComboBox, QLineEdit, QSlider)
    for widget in window.findChildren(QObject):
        if not isinstance(widget, (*focusable, QLabel)):
            continue
        if not enabled and isinstance(widget, QLabel):
            continue
        selector = widget.metaObject().className()
        style = widget.property("reviewBaseStyle")
        if style is None:
            style = widget.styleSheet()
            widget.setProperty("reviewBaseStyle", style)
        if enabled:
            style += (
                f"\n{selector} {{ background-color:{palette.background}; color:{palette.foreground}; }}"
                f"\n{selector}:disabled {{ color:#B5B5B5; }}"
            )
        if isinstance(widget, focusable):
            style += f"\n{selector}:focus {{ border:2px solid {palette.focus}; }}"
        widget.setStyleSheet(style)
    if enabled:
        root = window.centralWidget()
        base = root.property("reviewBaseStyle")
        if base is None:
            base = root.styleSheet()
            root.setProperty("reviewBaseStyle", base)
        root.setStyleSheet(base + f"\nQWidget#root {{ background-color:{palette.background}; }}")


class CompactReviewLayout(QObject):
    """Keep review actions readable at small native window widths."""

    def __init__(self, window, sidebar, content_layout):
        super().__init__(window)
        self.window = window
        self.sidebar = sidebar
        self.content_layout = content_layout
        self.compact = None
        self.update_width(window.width())

    def update_width(self, width):
        compact = width < 1180
        gutter = 15 if compact else 17 if width < 1390 else 22
        side_width = 164 if width < 940 else 206 if compact else 222 if width < 1390 else 242
        self.sidebar.setFixedWidth(side_width)
        self.content_layout.setContentsMargins(gutter, 3, gutter, 5)
        w = self.window
        w.raw_folder_label.setVisible(w._show_raw_source_label(width))
        w.thumb_slider.setVisible(not compact)
        if self.compact == compact:
            return
        self.compact = compact
        for control in (w.view_grid_btn, w.view_large_btn, w.view_list_btn, w.group_button):
            control.setText("" if compact else control.accessibleName())
