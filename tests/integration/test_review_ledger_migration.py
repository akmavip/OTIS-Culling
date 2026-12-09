"""A legacy review ledger is imported exactly once, including undone batches."""
import sqlite3
from otis_culling.app import MainWindow
from otis_culling.desktop.review_controller import ReviewHistory


def test_old_ledger_remains_intact_and_migration_is_idempotent(qtbot, tmp_path):
    legacy = tmp_path / "review_actions.db"
    old = ReviewHistory(legacy)
    old.record("a", None, True)
    old.record_many([("a", True, False), ("b", None, False)])
    old.undo()
    old.close()
    contents = legacy.read_bytes()
    for _ in range(2):
        w = MainWindow(data_dir=tmp_path)
        qtbot.addWidget(w)
        assert w.review_history.current_override("a") is True
        assert w.review_history.current_override("b") is None
        assert w.review_history.can_redo()
        with sqlite3.connect(tmp_path / "sessions.db") as fresh:
            assert fresh.execute("SELECT COUNT(*) FROM ui_review_history").fetchone()[0] == 3
        w.close()
        assert legacy.read_bytes() == contents


def test_partial_migration_failure_can_retry_without_duplicate_history(tmp_path):
    old = ReviewHistory(tmp_path / "review_actions.db")
    old.record_many([("a", None, False), ("b", None, True)])
    old.close()
    current = ReviewHistory(tmp_path / "sessions.db")
    current.connection.execute("""CREATE TRIGGER bad_copy BEFORE INSERT ON ui_review_history
         WHEN NEW.asset_id='b' BEGIN SELECT RAISE(ABORT,'injected fault'); END""")
    import pytest
    with pytest.raises(sqlite3.IntegrityError):
        current.import_previous(tmp_path / "review_actions.db")
    assert current.connection.execute("SELECT COUNT(*) FROM ui_review_history").fetchone()[0] == 0
    current.connection.execute("DROP TRIGGER bad_copy")
    current.import_previous(tmp_path / "review_actions.db")
    assert current.undo() == [("a", None), ("b", None)]
    current.close()


def test_settings_json_is_loaded_once_and_old_file_is_preserved(qtbot, tmp_path):
    import json
    prior = tmp_path / "settings.json"
    contents = json.dumps({"blur_sensitivity": 41})
    prior.write_text(contents, encoding="utf-8")
    w = MainWindow(data_dir=tmp_path)
    qtbot.addWidget(w)
    assert w.settings.blur_sensitivity == 41
    assert prior.read_text(encoding="utf-8") == contents
    w.close()
    prior.write_text('{"blur_sensitivity": 99}', encoding="utf-8")
    reopened = MainWindow(data_dir=tmp_path)
    qtbot.addWidget(reopened)
    assert reopened.settings.blur_sensitivity == 41
