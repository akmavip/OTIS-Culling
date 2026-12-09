"""Compact native strips for worker-provided photo thumbnails."""
from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QToolButton,
    QVBoxLayout, QWidget,
)


class _PhotoButton(QToolButton):
    previewRequested = Signal(str)
    openRequested = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.asset_id = None
        self._image = None
        self._caption_key = None
        self.setFixedSize(64, 74)
        self.setIconSize(QSize(60, 70))
        self.setObjectName('otisProgressPhoto')
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.badge = QLabel(self)
        self.badge.setObjectName('otisGroupSize')
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.clicked.connect(lambda: self.openRequested.emit(self.asset_id))

    def display(self, record, picture, group_size):
        filename = record.asset.path.name
        key = (record.asset.asset_id, filename, group_size)
        if key == self._caption_key and self._image is picture:
            self.show()
            return
        self._caption_key = key
        self.asset_id = record.asset.asset_id
        # The scaled pixmap is shared across strips. Refresh only on a pixel change.
        if self._image is not picture:
            self._image = picture
            self.setIcon(QIcon(picture) if picture is not None else QIcon())
        self.setText('' if picture is not None else self.fontMetrics().elidedText(
            filename, Qt.TextElideMode.ElideMiddle, 54))
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly if picture is not None
                                else Qt.ToolButtonStyle.ToolButtonTextOnly)
        caption = f'{filename} · Nhóm {group_size} ảnh' if group_size else filename
        self.setToolTip(caption)
        self.setAccessibleName('Xem ' + caption)
        if group_size:
            self.badge.setText(str(group_size))
            self.badge.adjustSize()
            self.badge.move(self.width() - self.badge.width() - 3,
                            self.height() - self.badge.height() - 3)
        self.badge.setVisible(bool(group_size))
        self.show()

    def enterEvent(self, event):
        super().enterEvent(event)
        if self.asset_id is not None:
            self.previewRequested.emit(self.asset_id)


class ProgressStrip(QWidget):
    """Render at most eight recent matches using the bounded live model's bytes."""
    previewRequested = Signal(str)
    openRequested = Signal(str)
    moreRequested = Signal()
    LIMIT = 8

    def __init__(self, label, accent, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        header = QHBoxLayout()
        dot = QFrame()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet(f'background:{accent};border-radius:4px;')
        header.addWidget(dot)
        header.addWidget(QLabel(label))
        self.count_label = QLabel()
        self.count_label.setObjectName('otisProgressNote')
        header.addWidget(self.count_label)
        header.addStretch()
        layout.addLayout(header)

        self.scroll = QScrollArea()
        self.scroll.viewport().setObjectName('otisProgressSurface')
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFixedHeight(92)
        self.scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        content = QWidget()
        content.setObjectName('otisProgressSurface')
        row = QHBoxLayout(content)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.buttons = []
        for _ in range(self.LIMIT):
            button = _PhotoButton(content)
            button.previewRequested.connect(self.previewRequested)
            button.openRequested.connect(self.openRequested)
            button.hide()
            row.addWidget(button)
            self.buttons.append(button)
        self.more = QToolButton(content)
        self.more.setObjectName('otisProgressMore')
        self.more.setFixedSize(48, 74)
        self.more.clicked.connect(lambda _checked=False: self.moreRequested.emit())
        self.more.hide()
        row.addWidget(self.more)
        row.addStretch(1)
        self.scroll.setWidget(content)
        layout.addWidget(self.scroll)
        self.empty = QLabel('Chưa thấy ảnh nào')
        self.empty.setObjectName('otisEmptyStrip')
        self.empty.setFixedHeight(62)
        layout.addWidget(self.empty)

    def update_records(self, records, *, count_text, groups, picture_for):
        self.count_label.setText(count_text)
        recent = records[-self.LIMIT:]
        for i, button in enumerate(self.buttons):
            if i < len(recent):
                record = recent[i]
                button.display(record, picture_for(record), groups.get(record.decision.group_id, 0))
            else:
                button.hide()
        remainder = len(records) - len(recent)
        self.more.setText(f'+{remainder}')
        self.more.setAccessibleName(f'Xem {remainder} ảnh khác trong làn')
        self.more.setVisible(remainder > 0)
        self.scroll.setVisible(bool(recent))
        self.empty.setVisible(not recent)
