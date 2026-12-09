from contextlib import closing
import sqlite3
from types import SimpleNamespace

from otis_culling.desktop.background_tasks import TaskManager, notification_text


def test_notification_text_is_readable_for_popup_toast_and_failed_action(tmp_path):
    destination = tmp_path / "Ảnh đã lọc"
    messages = [
        (dict(kind="copy", status="COMMITTED", dest=str(destination), copied=12),
         "Đã sao chép 12 tệp vào Ảnh đã lọc."),
        (dict(kind="copy", status="COMMITTED", copied=1), "Đã sao chép 1 tệp."),
        (dict(kind="copy", status="PARTIAL"), "Sao chép chưa hoàn tất. Mở Khôi phục để kiểm tra."),
        (dict(kind="copy", status="ABORTED"), "Không thể hoàn tất sao chép. Mở Khôi phục để kiểm tra."),
        (dict(kind="analysis", status="COMMITTED"), "Đã phân tích và lưu kết quả."),
        (dict(kind="analysis", status="FAILED"), "Phân tích chưa hoàn tất."),
        (dict(kind="refilter", status="COMMITTED"), "Đã lọc lại từ dữ liệu đã lưu."),
        (dict(kind="refilter", status="FAILED"), "Lọc lại chưa hoàn tất."),
    ]
    for event, expected in messages:
        assert notification_text(event) == expected


def test_delete_notifications_only_changes_the_notification_history():
    class NotificationWrites:
        mark_read = TaskManager.mark_read
        delete_notification = TaskManager.delete_notification
        delete_all_notifications = TaskManager.delete_all_notifications
        _write_notifications = TaskManager._write_notifications
        unread_count = TaskManager.unread_count

    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript("""
            CREATE TABLE otis_notifications (
                id INTEGER PRIMARY KEY, created_utc TEXT NOT NULL, read INTEGER NOT NULL
            );
            CREATE TABLE saved_runs (run_id TEXT PRIMARY KEY);
            INSERT INTO saved_runs VALUES ('run');
            INSERT INTO otis_notifications VALUES (1, 'a', 1), (2, 'b', 0);
        """)
        issues = []
        tasks = NotificationWrites()
        tasks.connection = connection
        tasks.notificationWarning = SimpleNamespace(emit=issues.append)

        assert tasks.delete_notification(2, "b") == 1
        assert tasks.unread_count() == 0
        with connection:
            connection.execute("INSERT INTO otis_notifications VALUES (NULL, 'new', 0)")
        assert tasks.delete_notification(2, "b") == 0
        assert not tasks.mark_read(2, "b")
        assert tasks.unread_count() == 1
        assert tasks.mark_read(2, "new")
        assert tasks.unread_count() == 0

        connection.execute("""CREATE TRIGGER protect_notice BEFORE DELETE ON otis_notifications
                              WHEN OLD.id = 2 BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        assert tasks.delete_all_notifications() is None
        assert connection.execute("SELECT id FROM otis_notifications ORDER BY id").fetchall() == [(1,), (2,)]
        assert len(issues) == 1
        connection.execute("DROP TRIGGER protect_notice")
        assert tasks.delete_all_notifications() == 2
        assert tasks.delete_all_notifications() == 0
        assert connection.execute("SELECT * FROM saved_runs").fetchall() == [("run",)]
