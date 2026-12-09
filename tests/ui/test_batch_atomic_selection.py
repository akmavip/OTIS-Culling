"""CM05: selected multi-photo review commits one durable action; undo/redo one step."""
from pathlib import Path
from PySide6.QtCore import QItemSelectionModel
from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis


def _record(tmp_path, name, status="OK"):
    path=tmp_path/(name+".jpg")
    path.write_bytes(b"original-"+name.encode())
    asset=PhotoAsset(name,path,tmp_path,path.name)
    return PhotoAnalysis(asset,PhotoDecision(name,auto_keep=True),status=status)


def _select(window, positions):
    sm=window.grid.selectionModel()
    for pos in positions:
        sm.select(window.model.index(pos,0),QItemSelectionModel.SelectionFlag.Select)


def test_selected_bulk_reject_one_undo_redo_even_after_restart(qtbot,tmp_path):
    store=tmp_path/"store"
    records=[_record(tmp_path,str(i)) for i in range(3)]
    before={x.asset.path.name:x.asset.path.read_bytes() for x in records}
    win=MainWindow(data_dir=store)
    qtbot.addWidget(win)
    win.model.replace(records)
    _select(win,[0,2])
    assert win.bulk_set_selected(False)==2
    assert [x.decision.is_kept for x in win.model.analyses]==[False,True,False]
    assert win.review_history.can_undo()
    win.undo_review()
    assert all(x.decision.is_kept for x in win.model.analyses)
    win.close()

    fresh=MainWindow(data_dir=store)
    qtbot.addWidget(fresh)
    fresh.model.replace([
        PhotoAnalysis(x.asset,PhotoDecision(x.asset.asset_id),status="OK")
        for x in records
    ])
    fresh.redo_review()
    assert [x.decision.is_kept for x in fresh.model.analyses]==[False,True,False]
    assert all(x.asset.path.read_bytes()==before[x.asset.path.name] for x in records)
    fresh.close()


def test_bulk_fails_atomically_when_unscored_asset_selected(qtbot,tmp_path):
    records=[_record(tmp_path,"a"),_record(tmp_path,"b",status="PENDING")]
    win=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(win)
    win.model.replace(records)
    _select(win,[0,1])
    assert win.bulk_set_selected(False)==0
    assert all(x.decision.override is None for x in win.model.analyses)
    assert not win.review_history.can_undo()
    win.close()


def test_new_bulk_action_after_undo_clears_redo_branch(qtbot,tmp_path):
    records=[_record(tmp_path,"a"),_record(tmp_path,"b")]
    win=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(win)
    win.model.replace(records)
    _select(win,[0,1])
    win.bulk_set_selected(False)
    win.undo_review()
    assert win.review_history.can_redo()
    win.bulk_set_selected(True)
    assert not win.review_history.can_redo()
    win.close()
