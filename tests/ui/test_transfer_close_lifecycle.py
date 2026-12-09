"""CM06/15: closing main window during COPY never destroys worker mid-transfer."""
from types import SimpleNamespace
from PySide6.QtCore import QThread

from otis_culling.app import MainWindow


class CooperativeTransferWorker(QThread):
    def run(self):
        while not self.isInterruptionRequested():
            self.msleep(10)


def test_parent_close_waits_for_transfer_thread(qtbot,tmp_path):
    window=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(window)
    window.show()
    worker=CooperativeTransferWorker(window)
    window._transfer_dialog=SimpleNamespace(copy_worker=worker)
    worker.start()
    qtbot.waitUntil(worker.isRunning,timeout=5000)
    try:
        window.close()
        assert window._close_pending
        assert worker.isInterruptionRequested()
        qtbot.waitUntil(worker.isFinished,timeout=5000)
        qtbot.waitUntil(lambda:not window.isVisible(),timeout=5000)
    finally:
        worker.requestInterruption()
        worker.wait(3000)
        window._transfer_dialog=None
        window.close()
