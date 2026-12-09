"""CM06: queued stale worker signals must not alter a new source generation."""
from pathlib import Path

from otis_culling.app import MainWindow,PreviewWorker,AnalysisWorker
from otis_culling.core import CullingSettings,PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis


def test_stale_preview_photo_and_completion_are_ignored(qtbot,tmp_path):
    win=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(win)
    first=PreviewWorker(tmp_path)
    second=PreviewWorker(tmp_path)
    win._preview_worker=second
    first.photo.connect(win._preview_photo)
    first.completed.connect(win._preview_done)
    p=tmp_path/"old.jpg"
    p.write_bytes(b"old")
    item=PhotoAnalysis(PhotoAsset("old",p,tmp_path,p.name),
                       PhotoDecision("old"),status="PENDING")
    first.photo.emit(item)
    first.completed.emit(1)
    qtbot.wait(20)
    assert win.model.rowCount()==0
    assert not win.preview_complete
    win.close()


def test_stale_analysis_progress_does_not_update_new_run(qtbot,tmp_path):
    win=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(win)
    old=AnalysisWorker(tmp_path,CullingSettings())
    current=AnalysisWorker(tmp_path,CullingSettings())
    win._analysis_worker=current
    old.progress.connect(win._analysis_progress)
    old.progress.emit(8,10)
    qtbot.wait(20)
    assert win.progress_bar.value()==0
    win.close()


def test_old_worker_failure_does_not_overwrite_new_run_state(qtbot,tmp_path):
    win=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(win)
    old=PreviewWorker(tmp_path)
    current=PreviewWorker(tmp_path)
    win._preview_worker=current
    old.failed.connect(win._worker_error)
    old.failed.emit("obsolete disk failure")
    qtbot.wait(20)
    assert win.last_error is None
    win.close()
