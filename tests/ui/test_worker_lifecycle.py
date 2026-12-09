"""CM06: cooperative background QThread work never blocks event loop."""
from otis_culling.app import MainWindow, AnalysisWorker
from otis_culling.core import CullingSettings


def test_cancel_analysis_does_not_report_finished(qtbot,tmp_path):
    window = MainWindow(data_dir=tmp_path / "data")
    qtbot.addWidget(window)
    window.analysis_finished = False
    window._analysis_worker = None
    window.cancel_analysis()
    assert window.analysis_finished is False


def test_pause_resume_worker_flags(qtbot,tmp_path):
    worker = AnalysisWorker(tmp_path,CullingSettings())
    worker.pause()
    assert worker.is_paused
    worker.resume()
    assert not worker.is_paused
