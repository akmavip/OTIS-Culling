"""A modal photo surface over its invoking window, including native mouse dismissal."""
from __future__ import annotations

from shiboken6 import isValid
from PySide6.QtCore import QElapsedTimer, QEvent, QItemSelectionModel, QObject, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QWindow
from PySide6.QtWidgets import QAbstractItemView, QAbstractScrollArea, QApplication, QDialog, QVBoxLayout, QWidget


_PRESS = QEvent.Type.MouseButtonPress
_DOUBLE = QEvent.Type.MouseButtonDblClick
_RELEASE = QEvent.Type.MouseButtonRelease
_MOVE = QEvent.Type.MouseMove


class _DismissSequence(QObject):
    """The original target disappears between native down/up events on Windows."""

    def __init__(self, dialog, owner, workspace, event):
        super().__init__(workspace)
        self.windows = (owner, dialog, workspace)
        self.handles = tuple(window.windowHandle() for window in self.windows)
        self.button = event.button()
        self.device = event.pointingDevice()
        self.modifiers = event.modifiers()
        self.point = event.globalPosition().toPoint()
        hints = QApplication.styleHints()
        self.distance = hints.mouseDoubleClickDistance()
        self.interval = hints.mouseDoubleClickInterval()
        self.first_timestamp = event.timestamp()
        self.elapsed = QElapsedTimer()
        self.elapsed.start()
        self.held = True
        self.second = event.type() == _DOUBLE
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._expire)
        self.timer.start(self.interval)
        QApplication.instance().installEventFilter(self)

    def _finish(self):
        QApplication.instance().removeEventFilter(self)
        self.timer.stop()
        self.deleteLater()

    def _expire(self):
        # A press held past the interval still owns its eventual release.
        if not self.held or not QApplication.mouseButtons() & self.button:
            self._finish()

    def _within_interval(self, event):
        stamp = event.timestamp()
        if self.first_timestamp and stamp >= self.first_timestamp:
            return stamp - self.first_timestamp <= self.interval
        return self.elapsed.elapsed() <= self.interval

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind not in (_PRESS, _DOUBLE, _RELEASE, _MOVE):
            return False
        if isinstance(watched, QWindow):
            in_scope = watched in self.handles
        elif isinstance(watched, QWidget):
            in_scope = watched.window() in self.windows
        else:
            return False
        if not in_scope or event.pointingDevice() != self.device:
            return False
        if kind == _MOVE:
            return self.held and bool(event.buttons() & self.button)
        if event.button() != self.button:
            return False
        if kind == _RELEASE:
            if not self.held:
                return False
            self.held = False
            if self.second or not self._within_interval(event):
                self._finish()
            return True
        delta = event.globalPosition().toPoint() - self.point
        matches = (self._within_interval(event)
                   and max(abs(delta.x()), abs(delta.y())) <= self.distance
                   and event.modifiers() == self.modifiers)
        if matches and (not self.second or (kind == _DOUBLE and self.held)):
            self.held = True
            self.second = True
            return True
        self._finish()
        return False


class DetailOverlay(QDialog):
    def __init__(self, parent, asset_id):
        owner = parent.window() if parent is not None else None
        modal = QApplication.activeModalWidget()
        ancestor = modal
        while owner is not None and ancestor is not None:
            if ancestor is owner:
                owner = modal
                break
            ancestor = ancestor.parentWidget()
        super().__init__(owner)
        self._owner = owner
        self._workspace = owner
        while self._workspace is not None and self._workspace.parentWidget() is not None:
            self._workspace = self._workspace.parentWidget().window()
        self._origin_asset = asset_id
        self._origin = owner.focusWidget() if owner is not None else None
        self._scroll_positions = []
        ancestor = self._origin
        while ancestor is not None:
            if isinstance(ancestor, QAbstractScrollArea):
                self._scroll_positions.append((ancestor, ancestor.horizontalScrollBar().value(),
                                                ancestor.verticalScrollBar().value()))
            if ancestor is owner:
                break
            ancestor = ancestor.parentWidget()
        self.panel = QWidget(self)
        self.panel.setObjectName("photoDetailPanel")
        self._frame = QVBoxLayout(self)
        self._frame.setContentsMargins(0, 0, 0, 0)
        self._frame.addWidget(self.panel)
        self._blank = [self, self.panel]
        self._workspace_bounds = None
        self._workspace_timer = QTimer(self)
        self._workspace_timer.setInterval(40)
        self._workspace_timer.timeout.connect(self._fit_workspace)
        if owner is not None:
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setWindowModality(Qt.WindowModality.WindowModal)
        self.finished.connect(self._restore_origin)

    def watch_background(self, *widgets):
        self._blank.extend(widgets)
        for surface in self._blank:
            surface.installEventFilter(self)

    def _fit_workspace(self):
        if self._workspace is None or not isValid(self._workspace):
            self._workspace_timer.stop()
            return
        size = self._workspace.size()
        bounds = QRect(self._workspace.mapToGlobal(QPoint()), size)
        if bounds == self._workspace_bounds:
            return
        self._workspace_bounds = bounds
        self.setGeometry(bounds)
        # Leave the surrounding workspace visible and available for dismissal.
        dx = max(12, (size.width() - min(1100, round(size.width() * .78))) // 2)
        dy = max(12, (size.height() - min(760, round(size.height() * .86))) // 2)
        self._frame.setContentsMargins(dx, dy, dx, dy)
        self._frame.activate()

    def showEvent(self, event):
        super().showEvent(event)
        if self._workspace is not None:
            self._workspace_bounds = None
            # Observe owner geometry without borrowing its native QEvent wrappers.
            self._workspace_timer.start()
            self._fit_workspace()

    def hideEvent(self, event):
        self._workspace_timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        if self._owner is None:
            return super().paintEvent(event)
        painter = QPainter(self)
        painter.fillRect(event.rect(), QColor(8, 10, 14, 158))
        painter.end()

    def eventFilter(self, watched, event):
        if (watched in self._blank and event.type() in (_PRESS, _DOUBLE)
                and event.button() == Qt.MouseButton.LeftButton):
            hit = self.childAt(self.mapFromGlobal(event.globalPosition().toPoint()))
            if hit is None or hit in self._blank:
                if self._owner is not None:
                    _DismissSequence(self, self._owner, self._workspace, event)
                self.dismiss_background()
                return True
        return super().eventFilter(watched, event)

    def dismiss_background(self):
        self.reject()

    def _restore_origin(self, _code):
        widget = self._origin
        if widget is None or not isValid(widget) or not self._owner.isVisible():
            return
        # Live strips recycle their buttons as analysis advances.
        if hasattr(widget, "asset_id") and widget.asset_id != self._origin_asset:
            widget = next((item for item in self._owner.findChildren(type(widget))
                           if item.isVisible() and item.asset_id == self._origin_asset), None)
        if widget is None or not widget.isVisible():
            return
        widget.setFocus(Qt.FocusReason.OtherFocusReason)
        for area, x, y in self._scroll_positions:
            if not isValid(area) or not area.isVisible():
                continue
            index = None
            if isinstance(area, QAbstractItemView) and hasattr(area.model(), "visible_index"):
                index = area.model().visible_index(self._origin_asset)
                if index.isValid():
                    area.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
            area.horizontalScrollBar().setValue(x)
            area.verticalScrollBar().setValue(y)
            if index is not None and index.isValid() and not area.viewport().rect().intersects(area.visualRect(index)):
                area.scrollTo(index)
