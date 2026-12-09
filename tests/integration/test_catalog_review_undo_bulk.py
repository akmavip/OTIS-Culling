"""CM05/13: durable user decisions survive undo, redo and batch after reopen."""
from pathlib import Path
from PIL import Image
from PySide6.QtCore import QItemSelectionModel
from otis_culling.app import MainWindow


def _window(qtbot,tmp_path):
    source=tmp_path/"photos"
    source.mkdir()
    for i in range(3):
        Image.new("RGB",(90,100),(40*i,70,140)).save(source/f"a{i}.jpg")
    win=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(win)
    win.set_source_folder(source)
    qtbot.waitUntil(lambda:win.preview_complete,timeout=20000)
    win.start_analysis()
    qtbot.waitUntil(lambda:win.analysis_finished,timeout=30000)
    return win,source


def test_undo_and_redo_persist_in_catalog_snapshot(qtbot,tmp_path):
    win,source=_window(qtbot,tmp_path)
    entry=win.session_catalog.list_runs()[0]
    record=win.model.analyses[0]
    before={p.name:p.read_bytes() for p in source.iterdir()}
    win.set_manual_choice(record.asset.asset_id,False)
    assert next(x for x in win.session_catalog.load_run(entry.run_id)
                if x.asset.asset_id==record.asset.asset_id).decision.override is False
    win.undo_review()
    restored=next(x for x in win.session_catalog.load_run(entry.run_id)
                  if x.asset.asset_id==record.asset.asset_id)
    assert restored.decision.override is None
    win.redo_review()
    restored=next(x for x in win.session_catalog.load_run(entry.run_id)
                  if x.asset.asset_id==record.asset.asset_id)
    assert restored.decision.override is False
    assert {p.name:p.read_bytes() for p in source.iterdir()}==before
    win.close()


def test_bulk_choices_and_one_undo_persist_as_one_revision(qtbot,tmp_path):
    win,source=_window(qtbot,tmp_path)
    entry=win.session_catalog.list_runs()[0]
    chosen=[win.model.index(0),win.model.index(1)]
    for index in chosen:
        win.grid.selectionModel().select(
            index,QItemSelectionModel.SelectionFlag.Select
        )
    assert win.bulk_set_selected(False)==2
    changed=[x for x in win.session_catalog.load_run(entry.run_id)
             if x.decision.override is False]
    assert len(changed)==2
    win.undo_review()
    restored=[x for x in win.session_catalog.load_run(entry.run_id)
              if x.decision.override is None]
    assert len(restored)==3
    win.close()
