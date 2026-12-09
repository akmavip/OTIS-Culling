"""Qt owns native models; Python GC must not destroy them on an image worker."""
import gc
import threading

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QThread, Qt

from otis_culling.app import MainWindow


def test_window_owns_every_native_item_model(qtbot, tmp_path):
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    assert window.model.parent() is window
    assert window.folder_model.parent() is window
    window.close()


def test_closed_models_are_deleted_by_gui_before_worker_gc(qapp, tmp_path):
    owner = threading.get_ident()
    destroyed = []
    window = MainWindow(data_dir=tmp_path / "state")
    models = [window.model, window.folder_model]
    for model in models:
        model.destroyed.connect(lambda: destroyed.append(threading.get_ident()),
                                Qt.ConnectionType.DirectConnection)
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not shiboken6.isValid(window)
    assert all(not shiboken6.isValid(model) for model in models)
    assert destroyed == [owner, owner]
    class Allocator(QThread):
        def run(self):
            for _ in range(3000):
                cycle = []
                cycle.append(cycle)
            gc.collect()
    worker = Allocator()
    worker.start()
    assert worker.wait(5000)
    assert destroyed == [owner, owner]
