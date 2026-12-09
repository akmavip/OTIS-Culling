"""CM13 UI: local run history, reopening, relink and safe forget."""
from pathlib import Path
from PIL import Image

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.history_dialog import HistoryDialog
from otis_culling.storage.session_catalog import SessionCatalog


def _record(source:Path)->PhotoAnalysis:
    photo=source/"portrait.jpg"
    if not photo.exists():
        Image.new("RGB",(120,90),(180,90,50)).save(photo)
    return PhotoAnalysis(
        PhotoAsset("a",photo,source,photo.name),
        PhotoDecision("a"),status="OK"
    )


def test_session_catalog_persists_and_forget_never_erases_source(tmp_path):
    root=tmp_path/"source"
    root.mkdir()
    rec=_record(root)
    data=rec.asset.path.read_bytes()
    store=tmp_path/"app"/"sessions.db"
    catalog=SessionCatalog(store)
    item=catalog.record_run(root,None,source_mode="JPG_PLUS_RAW",records=[rec])
    assert item.kept==1 and item.total==1
    catalog.close()
    catalog=SessionCatalog(store)
    history=catalog.list_runs()
    assert len(history)==1
    assert history[0].run_id==item.run_id
    assert catalog.forget(item.run_id)
    assert catalog.list_runs()==()
    assert rec.asset.path.read_bytes()==data
    catalog.close()


def test_history_dialog_shows_prior_session_and_marks_missing_drive(qtbot,tmp_path):
    root=tmp_path/"source"
    root.mkdir()
    rec=_record(root)
    catalog=SessionCatalog(tmp_path/"app"/"sessions.db")
    catalog.record_run(root,None,source_mode="JPG_PLUS_RAW",records=[rec])
    dialog=HistoryDialog(catalog)
    qtbot.addWidget(dialog)
    assert dialog.runs_list.count()==1
    assert "1 ảnh" in dialog.runs_list.item(0).text()
    root.rename(tmp_path/"detached")
    dialog.refresh()
    assert "Thiếu nguồn" in dialog.runs_list.item(0).text()
    assert dialog.selected_missing_source()
    catalog.close()
    dialog.close()


def test_main_window_records_completed_sessions_without_writing_source(qtbot,tmp_path):
    root=tmp_path/"source"
    root.mkdir()
    rec=_record(root)
    before=rec.asset.path.read_bytes()
    window=MainWindow(data_dir=tmp_path/"app")
    qtbot.addWidget(window)
    window.source_folder=root
    window._analysis_done([rec])
    assert window.session_catalog.list_runs()[0].total==1
    assert rec.asset.path.read_bytes()==before
    window.close()
    reopened=MainWindow(data_dir=tmp_path/"app")
    qtbot.addWidget(reopened)
    assert len(reopened.session_catalog.list_runs())==1
    reopened.close()
