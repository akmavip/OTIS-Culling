"""ACT054 back-to-source preserves audited catalog session and manual overrides."""
from pathlib import Path
from PIL import Image
from PySide6.QtCore import Qt
from otis_culling.app import MainWindow
from otis_culling.desktop.history_dialog import HistoryDialog


def test_act054_back_to_home_preserves_manual_decision_on_catalog_reopen(qtbot,monkeypatch,tmp_path):
    source=tmp_path/"source"
    source.mkdir()
    for name,color in (("a.jpg",(150,20,40)),("b.jpg",(30,80,130))):
        Image.new("RGB",(100,80),color).save(source/name)
    originals={p.name:p.read_bytes() for p in source.glob("*.jpg")}
    window=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(window)
    window.show()
    window.set_source_folder(source)
    qtbot.waitUntil(lambda:window.preview_complete,timeout=15000)
    window.start_analysis()
    qtbot.waitUntil(lambda:window.analysis_finished,timeout=30000)
    assert window.session_catalog.list_runs()
    run=window.session_catalog.list_runs()[0]
    item=window.model.analyses[0]
    window.set_manual_choice(item.asset.asset_id,False)
    assert window.model.find(item.asset.asset_id).decision.is_kept is False
    qtbot.mouseClick(window.back_button,Qt.MouseButton.LeftButton)
    assert window.model.rowCount()==0
    assert not window.analysis_finished
    assert not window.preview_complete
    assert len(window.session_catalog.list_runs())==1
    saved=window.session_catalog.load_run(run.run_id)
    assert next(x for x in saved if x.asset.asset_id==item.asset.asset_id).decision.override is False

    def select_history(dialog):
        dialog.selected_entry=run
        return dialog.DialogCode.Accepted
    monkeypatch.setattr(HistoryDialog,"exec",select_history)
    window.open_history()
    qtbot.waitUntil(lambda:window.analysis_finished and window.model.rowCount()==2,
                    timeout=10000)
    assert window.model.find(item.asset.asset_id).decision.override is False
    assert {p.name:p.read_bytes() for p in source.glob("*.jpg")}==originals
    window.close()


def test_act054_does_not_clear_active_analysis_without_cancelling(qtbot,tmp_path):
    from PySide6.QtCore import QThread
    class Running(QThread):
        def run(self):
            while not self.isInterruptionRequested():
                self.msleep(15)
    window=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(window)
    worker=Running(window)
    window._analysis_worker=worker
    worker.start()
    try:
        qtbot.waitUntil(worker.isRunning,timeout=1500)
        assert not window.back_to_home()
        assert worker.isRunning()
    finally:
        worker.requestInterruption()
        worker.wait(3000)
        window._analysis_worker=None
        window.close()
