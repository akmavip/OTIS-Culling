"""CM05: SQLite current decisions are authoritative; legacy JSON only migration/backup."""
import json
from pathlib import Path

from otis_culling.desktop.review_controller import ReviewHistory
from otis_culling.app import MainWindow


def test_sqlite_current_decisions_survive_restart_and_json_corruption(tmp_path,qtbot):
    root=tmp_path/"store"
    root.mkdir()
    legacy=root/"manual_overrides.json"
    legacy.write_text(json.dumps({"legacy":True}),encoding="utf8")
    window=MainWindow(data_dir=root)
    qtbot.addWidget(window)
    assert window.session_store.load_override("legacy") is True
    window.review_history.record("fresh",None,False)
    assert window.review_history.current_override("fresh") is False
    window.close()
    legacy.write_bytes(b"{garbled")
    window2=MainWindow(data_dir=root)
    qtbot.addWidget(window2)
    assert window2.session_store.load_override("legacy") is True
    assert window2.session_store.load_override("fresh") is False
    window2.close()


def test_undo_to_none_is_durable_without_stale_json_restore(tmp_path):
    path=tmp_path/"history.db"
    h=ReviewHistory(path)
    h.record("a",None,False)
    assert h.current_override("a") is False
    h.undo()
    assert h.current_override("a") is None
    h.close()
    h=ReviewHistory(path)
    assert h.current_override("a") is None
    assert h.redo()==("a",False)
    assert h.current_override("a") is False
    h.close()


def test_atomic_batch_revision_current_overrides(tmp_path):
    h=ReviewHistory(tmp_path/"history.db")
    h.record_many([("a",None,True),("b",None,False)])
    assert h.current_override("a") is True
    assert h.current_override("b") is False
    h.undo()
    assert h.current_override("a") is None
    assert h.current_override("b") is None
    h.close()
