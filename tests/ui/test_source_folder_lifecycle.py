"""Regression tests for queued QFileSystemModel events at window teardown."""
import pytest
from PySide6.QtCore import Q_ARG, QMetaObject, Qt
from PySide6.QtWidgets import QApplication

from otis_culling.app import MainWindow


@pytest.mark.parametrize("workflow", [2, 3])
def test_late_directory_notifications_are_ignored_after_close(qtbot, tmp_path, monkeypatch, workflow):
    window = MainWindow(tmp_path / "state", workflow_version=workflow)
    qtbot.addWidget(window)
    folders = window.otis_actions.folders
    folders.search.setText("wedding")
    renders = []
    monkeypatch.setattr(folders, "render", lambda: renders.append("render"))
    window.folder_model.directoryLoaded.emit(str(tmp_path))
    assert renders == ["render"]
    # A posted event can still arrive after a disconnect.
    assert QMetaObject.invokeMethod(folders, "_directory_loaded", Qt.ConnectionType.QueuedConnection,
                                    Q_ARG(str, str(tmp_path)))
    assert window.close()
    folders.shutdown()  # close can repeat while the app waits for a job
    window.folder_model.directoryLoaded.emit(str(tmp_path))
    QApplication.processEvents()
    assert renders == ["render"]


def test_slot_is_registered_before_first_filesystem_connection():
    from otis_culling.desktop.otis_actions import SourceFolders
    assert SourceFolders.staticMetaObject.indexOfSlot("_directory_loaded(QString)") >= 0


@pytest.mark.parametrize("workflow", [2, 3])
def test_settings_menu_matches_workflow(qtbot, tmp_path, workflow):
    window = MainWindow(tmp_path / "state", workflow_version=workflow)
    qtbot.addWidget(window)
    actions = window.otis_actions
    assert ("settings" in actions.menu_actions) == (workflow == 2)
    labels = [item.text() for item in window.settings_button.menu().actions()]
    assert labels.count("Cài đặt lọc…") == (1 if workflow == 2 else 0)
    assert labels.count("Thiết lập gu…") == (1 if workflow == 3 else 0)
