"""CM19 real Qt review and worker lifecycle action evidence."""
from pathlib import Path
from PySide6.QtCore import Qt, QThread, QItemSelectionModel
from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.workflows.cancel import CancelToken


def test_act026_027_review_keep_reject_selected_buttons(qtbot,tmp_path):
    w=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(w)
    source=tmp_path/"photo.jpg"
    source.write_bytes(b"immutable photo")
    item=PhotoAnalysis(
        PhotoAsset("p",source,tmp_path,source.name),
        PhotoDecision("p",auto_keep=True),status="OK"
    )
    w.model.replace([item])
    w.grid.selectionModel().select(
        w.model.index(0,0),QItemSelectionModel.SelectionFlag.Select
    )
    qtbot.mouseClick(w.batch_reject_btn,Qt.MouseButton.LeftButton)
    assert item.decision.is_kept is False
    w.grid.selectionModel().select(
        w.model.index(0,0),QItemSelectionModel.SelectionFlag.Select
    )
    qtbot.mouseClick(w.batch_keep_btn,Qt.MouseButton.LeftButton)
    assert item.decision.is_kept is True
    assert source.read_bytes()==b"immutable photo"


class CooperativeWorker(QThread):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.cancel_token=CancelToken()

    def run(self):
        while not self.isInterruptionRequested() and not self.cancel_token.is_cancelled():
            self.msleep(20)

    def pause(self):
        self.cancel_token.pause()

    def resume(self):
        self.cancel_token.resume()


def test_act040_041_042_buttons_pause_resume_cancel_live_worker(qtbot,tmp_path):
    w=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(w)
    worker=CooperativeWorker(w)
    w._analysis_worker=worker
    worker.start()
    qtbot.waitUntil(worker.isRunning,timeout=2000)
    w.pause_button.setEnabled(True)
    w.cancel_button.setEnabled(True)
    try:
        qtbot.mouseClick(w.pause_button,Qt.MouseButton.LeftButton)
        assert worker.cancel_token.is_paused
        assert w.resume_button.isEnabled()
        qtbot.mouseClick(w.resume_button,Qt.MouseButton.LeftButton)
        assert not worker.cancel_token.is_paused
        qtbot.mouseClick(w.cancel_button,Qt.MouseButton.LeftButton)
        # QThread clears its interruption flag when run() returns.
        assert worker.cancel_token.is_cancelled()
        qtbot.waitUntil(lambda:not worker.isRunning(),timeout=3000)
        assert not w.analysis_finished
        assert w.progress_bar.value()<100
    finally:
        worker.cancel_token.cancel()
        worker.requestInterruption()
        worker.wait(3000)
        w._analysis_worker=None
        w.close()
