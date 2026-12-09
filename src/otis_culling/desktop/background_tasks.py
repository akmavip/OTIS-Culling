"""GUI-thread ownership of confirmed COPY plans and persistent notifications.

The copy service remains authoritative for file verification and journals.
Locks protect concurrent in-process operations until native worker completion.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from PySide6.QtCore import QObject, QPoint, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from ..storage.transactions import atomic_write
from ..storage.notification_snapshot import ensure_schema, insert_notification, read_notifications, snapshot_lines
from ..transfers.journal import TornJournal, read_events, validate_transaction_id
from ..transfers.preflight import _reject_reparse
from .transfer_dialog import CopyWorker

LOG = logging.getLogger(__name__)


def _path_key(value):
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("ABSOLUTE_JOB_PATH_REQUIRED")
    _reject_reparse(path)
    return Path(os.path.normcase(str(path.resolve(strict=False))))


def _overlap(a, b):
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


@dataclass(frozen=True)
class JobPaths:
    reads: frozenset[Path]
    writes: frozenset[Path]
    transactions: frozenset[str] = frozenset()

    def __iter__(self):
        yield self.reads
        yield self.writes

    def conflicts(self, other):
        return bool(self.transactions & other.transactions or
                    any(_overlap(a, b) for a in self.writes for b in other.reads | other.writes) or
                    any(_overlap(a, b) for a in self.reads for b in other.writes))


def job_paths(plan) -> JobPaths:
    """Include all source roots and aggregate/child destinations, never string prefixes."""
    reads, writes, transactions = set(), set(), set()
    pending = [plan]
    while pending:
        current = pending.pop()
        tx_id = current.tx_id
        validate_transaction_id(tx_id)
        if tx_id in transactions:
            raise ValueError("DUPLICATE_TRANSACTION_ID")
        transactions.add(tx_id)
        for name in ("source_root", "raw_root"):
            root = getattr(current, name, None)
            if root is not None:
                reads.add(_path_key(root))
        writes.add(_path_key(current.dest_root))
        pending.extend(getattr(current, "plans", ()))
    if not reads or not writes:
        raise ValueError("MISSING_JOB_ROOTS")
    return JobPaths(frozenset(reads), frozenset(writes), frozenset(transactions))


def _recovery_paths(plan_or_paths):
    if hasattr(plan_or_paths, "dest_root"):
        paths = job_paths(plan_or_paths)
        return JobPaths(frozenset(), paths.reads | paths.writes, paths.transactions)
    if isinstance(plan_or_paths, (str, os.PathLike)):
        plan_or_paths = (plan_or_paths,)
    writes = frozenset(_path_key(value) for value in plan_or_paths)
    if not writes:
        raise ValueError("MISSING_RECOVERY_ROOTS")
    return JobPaths(frozenset(), writes)


@dataclass(frozen=True)
class _Job:
    id: str
    worker: object
    plan: object
    run_id: str | None
    journal_root: Path


class TaskManager(QObject):
    taskFinished = Signal(dict)
    notificationWarning = Signal(str)

    def __init__(self, connection: sqlite3.Connection, parent=None):
        super().__init__(parent)
        self.connection = connection
        self._jobs = {}
        self._locks = {}
        self._accepting = True
        ensure_schema(connection)

    def running(self) -> bool:
        # Queued finished handling must complete before the database can close.
        return bool(self._jobs or self._locks)

    def active_jobs(self) -> tuple:
        return tuple(job.worker for job in self._jobs.values())

    def stop_accepting(self):
        self._accepting = False

    def _conflicts(self, paths):
        return any(paths.conflicts(held) for held in self._locks.values())

    def conflicts(self, plan_or_paths) -> bool:
        try:
            paths = (job_paths(plan_or_paths) if hasattr(plan_or_paths, "dest_root")
                     else _recovery_paths(plan_or_paths))
            return self._conflicts(paths)
        except (OSError, ValueError, TypeError, AttributeError):
            return True

    def conflicts_read(self, roots) -> bool:
        try:
            paths = JobPaths(frozenset(_path_key(root) for root in roots if root is not None),
                             frozenset())
            return self._conflicts(paths)
        except (OSError, ValueError, TypeError):
            return True

    def reserve_recovery(self, job_id: str, plan_or_paths) -> bool:
        if not self._accepting or not job_id or job_id in self._locks:
            return False
        try:
            paths = _recovery_paths(plan_or_paths)
            if self._conflicts(paths):
                return False
        except (OSError, ValueError, TypeError, AttributeError):
            return False
        self._locks[job_id] = paths
        return True

    def release_recovery(self, job_id: str) -> None:
        if job_id not in self._jobs:
            self._locks.pop(job_id, None)

    def submit_copy(self, plan, journal_root: Path, *, run_id: str | None) -> str | None:
        if not self._accepting or getattr(plan, "mode", "COPY") != "COPY":
            return None
        try:
            snapshot = deepcopy(plan)
            paths = job_paths(snapshot)
            if self._conflicts(paths):
                return None
            journal_root = Path(journal_root)
            _path_key(journal_root)
        except (OSError, ValueError, TypeError, AttributeError):
            return None
        job_id = uuid4().hex
        worker = None
        try:
            worker = CopyWorker(snapshot, journal_root, self)
            self._locks[job_id] = paths
            self._jobs[job_id] = _Job(job_id, worker, snapshot, run_id, journal_root)
            worker.finished.connect(self._worker_finished, Qt.ConnectionType.QueuedConnection)
            worker.start()
            return job_id
        except Exception:
            LOG.exception("COPY worker launch failed")
            # A started worker must keep its lock until finished.
            if worker is not None and worker.isRunning():
                return job_id
            self._jobs.pop(job_id, None)
            self._locks.pop(job_id, None)
            if worker is not None:
                worker.deleteLater()
            return None

    @staticmethod
    def _verified_partial(job, published):
        # A failed outcome can contain paths published before their verification.
        verified = set()
        known = set(published)
        children = getattr(job.plan, "plans", ()) or (job.plan,)
        for child in children:
            try:
                events = read_events(job.journal_root, child.tx_id)
            except TornJournal as exc:
                events = exc.events
            except (OSError, ValueError, TypeError):
                continue
            for row in events:
                member = row.get("member")
                if row.get("stage") != "ITEM_VERIFIED" or not isinstance(member, str):
                    continue
                try:
                    relative = (child.dest_root / member).relative_to(job.plan.dest_root).as_posix()
                except ValueError:
                    continue
                if relative in known:
                    verified.add(relative)
        return len(verified)

    @Slot()
    def _worker_finished(self):
        worker = self.sender()
        job = next((job for job in self._jobs.values() if job.worker is worker), None)
        if job is None or worker.isRunning():
            return
        try:
            outcome = worker.outcome
            status = str(getattr(outcome, "status", "UNKNOWN"))
            published = tuple(getattr(outcome, "copied", ()) or ())
            diagnostic = str(getattr(outcome, "diagnostic", "") or "")
            if outcome is None:
                diagnostic = "WORKER_FINISHED_WITHOUT_OUTCOME"
            # A partial result lists published paths, not necessarily fully verified
            # files. Keep that distinction visible; never offer its destination.
            count = len(published) if status == "COMMITTED" else self._verified_partial(job, published)
            if status != "COMMITTED" and published:
                diagnostic = (diagnostic + f"; published={len(published)}; journal_verified={count}").strip("; ")
            event = self.notify(kind="copy", status=status, run_id=job.run_id,
                                dest=str(job.plan.dest_root) if status == "COMMITTED" else None,
                                diagnostic=diagnostic, job_id=job.id, copied=count)
        finally:
            self._jobs.pop(job.id, None)
            self._locks.pop(job.id, None)
            worker.deleteLater()
        self.taskFinished.emit(event)

    def notify(self, *, kind: str, status: str, run_id: str | None,
               dest: str | None = None, diagnostic: str = "", job_id: str | None = None,
               copied: int = 0, result: dict | None = None) -> dict:
        event = dict(id=None, job_id=job_id, kind=kind, status=status,
                     dest=dest if status == "COMMITTED" else None, run_id=run_id,
                     diagnostic=diagnostic, copied=int(copied),
                     created_utc=datetime.now(timezone.utc).isoformat(), read=False)
        if result is not None and kind in ("analysis", "refilter") and status == "COMMITTED":
            event["result"] = deepcopy(result)
        try:
            event["id"] = insert_notification(self.connection, event)
        except sqlite3.Error as exc:
            # The copy journal is authoritative even if this secondary DB fails.
            event["id"] = None
            event["notification_error"] = str(exc)
            LOG.exception("Notification write failed; transaction status is unchanged")
            self.notificationWarning.emit(str(exc))
        return event

    def notifications(self, limit: int = 20) -> list[dict]:
        try:
            return read_notifications(self.connection, limit)
        except sqlite3.Error:
            LOG.exception("Notification read failed")
            return []

    def unread_count(self) -> int:
        try:
            return int(self.connection.execute(
                "SELECT COUNT(*) FROM otis_notifications WHERE read=0").fetchone()[0])
        except sqlite3.Error:
            LOG.exception("Notification count failed")
            return 0

    def mark_read(self, notification_id: int, created_utc: str | None = None) -> bool | None:
        statement = "UPDATE otis_notifications SET read=1 WHERE id=?"
        args = (notification_id,)
        if created_utc is not None:
            statement += " AND created_utc=?"
            args += (created_utc,)
        changed = self._write_notifications(statement, args)
        return None if changed is None else changed > 0

    def delete_notification(self, notification_id: int, created_utc: str) -> int | None:
        # SQLite may reuse the last row ID after deletion.
        return self._write_notifications(
            "DELETE FROM otis_notifications WHERE id=? AND created_utc=?",
            (notification_id, created_utc),
        )

    def delete_all_notifications(self) -> int | None:
        return self._write_notifications("DELETE FROM otis_notifications")

    def _write_notifications(self, statement: str, args: tuple = ()) -> int | None:
        try:
            with atomic_write(self.connection):
                return self.connection.execute(statement, args).rowcount
        except sqlite3.Error as exc:
            LOG.exception("Notification update failed")
            self.notificationWarning.emit(str(exc))
            return None


def notification_text(event):
    kind, status = event.get("kind"), event.get("status")
    if kind == "copy":
        if status == "COMMITTED":
            dest = event.get("dest") or ""
            copied = f"Đã sao chép {event.get('copied', 0)} tệp"
            return f"{copied} vào {Path(dest).name or dest}." if dest else f"{copied}."
        if status == "PARTIAL":
            return "Sao chép chưa hoàn tất. Mở Khôi phục để kiểm tra."
        return "Không thể hoàn tất sao chép. Mở Khôi phục để kiểm tra."
    if kind in ("analysis", "refilter") and status == "COMMITTED":
        # v11.18 PD-08: folder name and total run time when the snapshot has them.
        result = event.get("result") if isinstance(event.get("result"), dict) else {}
        elapsed, folder = result.get("elapsed_s"), result.get("folder")
        if type(elapsed) is int or folder:
            from .elapsed_text import format_elapsed
            verb = "Đã lọc xong" if kind == "analysis" else "Đã lọc lại"
            text = f"{verb} {folder}" if folder else verb
            return text + (f" trong {format_elapsed(elapsed)}." if type(elapsed) is int else ".")
    if kind == "analysis" and status == "CANCELLED":
        # v11.18 PD-09: the diagnostic carries a display-only "sau … · x/N ảnh".
        detail = (event.get("diagnostic") or "").strip()
        return f"Đã dừng phân tích {detail}." if detail else "Đã dừng phân tích."
    if kind == "refilter":
        return "Đã lọc lại từ dữ liệu đã lưu." if status == "COMMITTED" else "Lọc lại chưa hoàn tất."
    if kind == "analysis":
        return "Đã phân tích và lưu kết quả." if status == "COMMITTED" else "Phân tích chưa hoàn tất."
    return "Tác vụ đã hoàn tất." if status == "COMMITTED" else "Tác vụ chưa hoàn tất."


class Toast(QFrame):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("otisTaskToast")
        self.setStyleSheet(
            "QFrame#otisTaskToast {background:#202a35; border:1px solid #8e7750; border-radius:7px;}"
            "QLabel {color:#e5e9ef; background:transparent;}"
        )
        self.label = QLabel(self)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.addWidget(self.label)
        self._callback = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(4000)
        self.timer.timeout.connect(self.dismiss)
        self.hide()

    def reposition(self):
        parent = self.parentWidget()
        if parent is None:
            return
        self.setFixedWidth(max(1, min(360, parent.width() - 32)))
        self.adjustSize()
        self.move(max(0, parent.width() - self.width() - 16),
                  max(0, parent.height() - self.height() - 16))

    def show_notice(self, message, callback=None):
        self._callback = callback
        self.label.setText(message)
        self.setAccessibleName(message)
        self.reposition()
        self.show()
        self.raise_()
        self.timer.start()

    def dismiss(self):
        self.timer.stop()
        self._callback = None
        self.hide()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            callback = self._callback
            self.dismiss()
            if callback is not None:
                callback()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class NotificationBell(QToolButton):
    activated = Signal(dict)
    _NOTICE_WIDTH = 350
    _LIST_MAX_HEIGHT = 420

    def __init__(self, tasks, parent=None):
        super().__init__(parent)
        from .otis_shell import icon

        self.tasks = tasks
        self.setObjectName("otisNotificationBell")
        self.setFixedSize(42, 32)
        self.setIcon(icon("bell", "#ecd39f"))
        self.setIconSize(QSize(18, 18))
        self.setStyleSheet("""
            QToolButton#otisNotificationBell { background:#20242c; border:1px solid #343b47; border-radius:5px; }
            QToolButton#otisNotificationBell:hover { background:#2d333d; }
            QToolButton#otisNotificationBell:focus { border:2px solid #e9cb8a; }
        """)
        self.badge = QLabel(self)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.badge.setStyleSheet("color:#211a0d; background:#edcb84; border-radius:6px; font:700 9px 'Segoe UI';")

        self.popup = QFrame(self, Qt.WindowType.Popup)
        self.popup.setObjectName("otisNotificationPopup")
        self.popup.setAccessibleName("Thông báo")
        self.popup.hide()
        self.popup.setStyleSheet("""
            QFrame#otisNotificationPopup {background:#20252d; border:1px solid #39424f; border-radius:6px;}
            QLabel {color:#e2e7ef; background:transparent; font:12px 'Segoe UI';}
            QLabel#noticeTitle {font:700 14px 'Segoe UI';}
            QLabel#noticeHeading {font:700 13px 'Segoe UI';}
            QLabel#noticeTime, QLabel#noticeEmpty {color:#b5becb; font:11px 'Segoe UI';}
            QPushButton {color:#ecd39f; background:#2d333d; border:1px solid #495464;
                         border-radius:5px; padding:5px 8px; font:700 12px 'Segoe UI';}
            QPushButton:hover, QPushButton:focus {border-color:#e9cb8a;}
            QPushButton:disabled {color:#89919d; background:#252b34; border-color:#35404d;}
            QListWidget {background:transparent; border:0; outline:0;}
            QListWidget::item {background:transparent; border:1px solid transparent; border-radius:6px;}
            QListWidget::item:hover {border-color:#7b8799;}
            QListWidget::item:selected {background:#504126; border-color:#e9cb8a;}
            QFrame#otisNoticeCard {background:#252b34; border:1px solid #35404d; border-radius:5px;}
            QFrame#otisNoticeCard[unread="true"] {background:#302a20; border-color:#806a43;}
        """)
        self.delete_button = QPushButton("Xóa", self.popup)
        self.delete_all_button = QPushButton("Xóa tất cả", self.popup)
        self.delete_button.setToolTip("Xóa thông báo đang chọn")
        self.delete_all_button.setToolTip("Xóa toàn bộ lịch sử thông báo")
        heading = QLabel("Thông báo", self.popup)
        heading.setObjectName("noticeTitle")
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header = QHBoxLayout()
        header.addWidget(self.delete_button)
        header.addWidget(heading, 1)
        header.addWidget(self.delete_all_button)

        self.notices = QListWidget(self.popup)
        self.notices.setAccessibleName("Danh sách thông báo")
        self.notices.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.notices.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.notices.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.notices.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.empty = QLabel("Chưa có thông báo", self.popup)
        self.empty.setObjectName("noticeEmpty")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setMinimumHeight(45)

        layout = QVBoxLayout(self.popup)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        layout.addLayout(header)
        layout.addWidget(self.notices)
        layout.addWidget(self.empty)

        self.clicked.connect(self._toggle_popup)
        self.delete_button.clicked.connect(self._delete_selected)
        self.delete_all_button.clicked.connect(self._delete_all)
        self.notices.itemSelectionChanged.connect(self._update_actions)
        self.notices.itemDoubleClicked.connect(self._open_notice)
        enter = QShortcut(QKeySequence(Qt.Key.Key_Return), self.notices)
        enter.setContext(Qt.ShortcutContext.WidgetShortcut)
        enter.activated.connect(self._open_selected)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self.popup, self.popup.close)
        self.refresh()

    def refresh(self):
        count = self.tasks.unread_count()
        self.badge.setText(str(count) if count < 100 else "99+")
        width = max(13, self.badge.fontMetrics().horizontalAdvance(self.badge.text()) + 5)
        self.badge.setGeometry(self.width() - width - 1, 1, width, 13)
        self.badge.setVisible(count > 0)
        self.setAccessibleName(f"Thông báo, {count} chưa đọc")
        self.setToolTip(self.accessibleName())
        if self.popup.isVisible():
            self._populate()
            self._place_popup()

    def _toggle_popup(self):
        if self.popup.isVisible():
            self.popup.close()
            return
        self._populate()
        self._place_popup()
        self.popup.show()
        if self.notices.count():
            self.notices.setFocus()

    def _place_popup(self):
        available = self.screen().availableGeometry()
        self.popup.setFixedWidth(min(self._NOTICE_WIDTH, available.width()))
        self.popup.adjustSize()
        self.popup.layout().activate()
        anchor = self.mapToGlobal(QPoint(self.width(), self.height()))
        x = max(available.left(), min(anchor.x() - self.popup.width(), available.right() - self.popup.width() + 1))
        y = anchor.y()
        if y + self.popup.height() > available.bottom() + 1:
            y = max(available.top(), self.mapToGlobal(QPoint()).y() - self.popup.height())
        self.popup.move(x, y)

    def _populate(self):
        selected = self.notices.selectedItems()
        previous = selected[0].data(Qt.ItemDataRole.UserRole) if selected else None
        scroll = self.notices.verticalScrollBar().value() if self.popup.isVisible() else 0
        self.notices.clear()
        height = 0
        for event in self.tasks.notifications(20):
            item = self._add_notice(event)
            height += item.sizeHint().height()
            if previous and (event["id"], event["created_utc"]) == (previous["id"], previous["created_utc"]):
                self.notices.setCurrentItem(item)
        has_notices = self.notices.count() > 0
        self.empty.setVisible(not has_notices)
        self.notices.setVisible(has_notices)
        height_limit = min(self._LIST_MAX_HEIGHT, max(1, self.screen().availableGeometry().height() - 70))
        self.notices.setFixedHeight(min(height, height_limit))
        self.notices.doItemsLayout()
        self.notices.verticalScrollBar().setValue(scroll)
        self._update_actions()

    def _add_notice(self, event):
        title = {"copy": "Chuyển ảnh Đạt", "refilter": "Lọc lại", "analysis": "Phân tích ảnh"}.get(
            event.get("kind"), "Tác vụ")
        content = notification_text(event)
        path = event.get("dest") or ""
        try:
            time = datetime.fromisoformat(event["created_utc"]).astimezone().strftime("%d/%m/%Y %H:%M")
        except (KeyError, TypeError, ValueError):
            time = "—"
        read = bool(event.get("read"))
        status = "Đã đọc" if read else "Chưa đọc"

        row = QWidget(self.notices)
        # The list handles selection and double-clicks through the decorative card.
        row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(3, 3, 3, 3)
        card = QFrame(row)
        card.setObjectName("otisNoticeCard")
        card.setProperty("unread", not read)
        row_layout.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(3)
        details = snapshot_lines(event)
        for text, role in ((title, "noticeHeading"), (content, "noticeMessage"),
                           *((line, "noticeMessage") for line in details),
                           (path, "noticePath"), (f"{time} · {status}", "noticeTime")):
            if not text:
                continue
            label = QLabel(card)
            label.setObjectName(role)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.ensurePolished()
            elide = Qt.TextElideMode.ElideMiddle if role == "noticePath" else Qt.TextElideMode.ElideRight
            label.setText(label.fontMetrics().elidedText(text, elide, self._NOTICE_WIDTH - 62))
            layout.addWidget(label)

        description = "\n".join(filter(None, (content, *details, path, f"{time} · {status}")))
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, event)
        item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{title}, {status}")
        item.setData(Qt.ItemDataRole.AccessibleDescriptionRole, description)
        item.setToolTip(description)
        item.setSizeHint(QSize(0, row_layout.totalSizeHint().height()))
        self.notices.addItem(item)
        self.notices.setItemWidget(item, row)
        return item

    def _update_actions(self):
        self.delete_button.setEnabled(bool(self.notices.selectedItems()))
        self.delete_all_button.setEnabled(self.notices.count() > 0)

    def _delete_selected(self):
        selected = self.notices.selectedItems()
        if selected:
            event = selected[0].data(Qt.ItemDataRole.UserRole)
            if self.tasks.delete_notification(event["id"], event["created_utc"]) is not None:
                self.refresh()

    def _delete_all(self):
        if self.tasks.delete_all_notifications() is not None:
            self.refresh()

    def _open_selected(self):
        selected = self.notices.selectedItems()
        if selected:
            self._open_notice(selected[0])

    def _open_notice(self, item):
        event = item.data(Qt.ItemDataRole.UserRole)
        self.popup.close()
        self.activated.emit(event)
