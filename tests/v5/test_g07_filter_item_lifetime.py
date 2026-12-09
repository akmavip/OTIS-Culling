"""Refreshing legacy filters must not leave wrappers for destroyed Qt items."""
import shiboken6
from PySide6.QtCore import QItemSelectionModel
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QListView, QMenu

from otis_culling.app import MainWindow


def test_refresh_releases_native_heading_ownership_before_item_addresses_are_reused(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    assert window.model.filter_index is None, "exercise the preserved legacy workflow"
    picker = window.detail_filter
    expected_rows = [(picker.itemText(i), picker.itemData(i)) for i in range(picker.count())]
    assert len(expected_rows) >= 3
    for cycle in range(8):
        headings = [picker.model().item(i) for i in range(picker.count())
                    if picker.itemData(i) is None]
        assert len(headings) == 2 and all(not item.isEnabled() for item in headings)
        window._refresh_issue_counts()
        # PySide may detach the previous C++ item and transfer ownership to its
        # retained wrapper, or invalidate it. A valid NON-owning wrapper would
        # instead name deleted storage and poison later native type conversion.
        ownership = [(shiboken6.isValid(item), shiboken6.ownedByPython(item))
                     for item in headings]
        assert all(not valid or owned for valid, owned in ownership), (cycle, ownership)
        assert [(picker.itemText(i), picker.itemData(i))
                for i in range(picker.count())] == expected_rows
        assert picker.currentData() == "ANY"
        menu = QMenu(window)
        assert isinstance(menu.addAction("Lifetime probe"), QAction)
        view = QListView(window)
        view.setModel(window.model)
        assert isinstance(view.selectionModel(), QItemSelectionModel)
        menu.deleteLater()
        view.deleteLater()
