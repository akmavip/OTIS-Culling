"""Compact switch with native checkbox keyboard and accessibility behavior."""
from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QCheckBox


class SwitchControl(QCheckBox):
    def __init__(self, text=""):
        super().__init__(text)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setMinimumSize(self.sizeHint())
        if text:
            self.setAccessibleName(text)
        else:
            self.setFixedSize(self.sizeHint())

    def sizeHint(self):
        return QSize(34 + (7 + self.fontMetrics().horizontalAdvance(self.text()) if self.text() else 0), 26)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled, checked = self.isEnabled(), self.isChecked()
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        x = self.width() - 33 if rtl else 1
        y = (self.height() - 17) // 2
        outline = "#efd296" if self.hasFocus() else "#87909e"
        track = "#997c48" if checked else "#3d4754"
        knob = "#ffe3a9" if checked else "#dce2eb"
        if not enabled:
            track, knob, outline = "#303741", "#959fad", "#626e7e"
        elif self.underMouse():
            track = "#aa8a50" if checked else "#4b5666"
        painter.setPen(QColor(outline))
        painter.setBrush(QColor(track))
        painter.drawRoundedRect(x, y, 31, 17, 8, 8)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(knob))
        painter.drawEllipse(x + (16 if checked != rtl else 3), y + 3, 11, 11)
        if self.text():
            label = QRect(0 if rtl else 40, 0, max(0, self.width() - 40), self.height())
            painter.setPen(QColor("#e5e7eb" if enabled else "#939ca9"))
            painter.drawText(label, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeading, self.text())
        painter.end()
