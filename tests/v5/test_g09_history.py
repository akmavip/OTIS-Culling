from types import SimpleNamespace

from PySide6.QtGui import QGuiApplication
from otis_culling.desktop.history_dialog import HistoryDialog


def entry(root):
    return SimpleNamespace(run_id="r1", source_root=root, raw_root=None,
                           created_at_utc="2026-11-27T10:00:00",
                           total=3, kept=1, rejected=1, review_count=1)


def test_basename_first_full_path_in_tooltip_and_copy(qtbot, tmp_path):
    root = tmp_path / "Album Cưới A"
    root.mkdir()
    dialog = HistoryDialog(SimpleNamespace(list_runs=lambda: [entry(root)]))
    qtbot.addWidget(dialog)
    item = dialog.runs_list.item(0)
    assert item.text().startswith("Album Cưới A · 2026-11-27T10:00")
    assert item.toolTip() == str(root)
    dialog.copy_path_button.click()
    assert QGuiApplication.clipboard().text() == str(root)


def test_copy_without_selected_history_does_not_change_clipboard(qtbot):
    dialog = HistoryDialog(SimpleNamespace(list_runs=lambda: []))
    qtbot.addWidget(dialog)
    QGuiApplication.clipboard().setText("unchanged")
    assert not dialog.copy_selected_path()
    assert QGuiApplication.clipboard().text() == "unchanged"
