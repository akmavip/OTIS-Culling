"""Independent G6 keyboard/queue contract, without inventing pair evidence."""
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QPushButton
from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.detail_dialog import PhotoDetailDialog
from otis_culling.engine import PhotoAnalysis


def record(tmp_path, name, action="review"):
    path=tmp_path/(name+".jpg")
    Image.new("RGB",(80,60),(120,60,30)).save(path)
    row=PhotoAnalysis(PhotoAsset(name,path,tmp_path,path.name),PhotoDecision(name),status="OK",workflow_version=3)
    row.decision.auto_keep=action!="reject"
    row.quality_evidence["policy_result"]={"action":action,"winning":"EYE_UNCERTAIN","rules":[]}
    return row


def test_space_keep_only_v5_grid_does_not_toggle_kept_photo(qtbot,tmp_path,monkeypatch):
    w=MainWindow(tmp_path/"state",workflow_version=3)
    qtbot.addWidget(w)
    a=record(tmp_path,"a","keep")
    b=record(tmp_path,"b","reject")
    w.model.replace([a,b])
    w.show()
    w.grid.setFocus()
    calls=[]
    def save(asset,keep):
        calls.append((asset,keep))
        w.model.find(asset).decision.override=keep
        return 1
    monkeypatch.setattr(w,"set_manual_choice",save)
    w.grid.setCurrentIndex(w.model.visible_index("a"))
    qtbot.keyClick(w.grid,Qt.Key.Key_Space)
    assert calls==[]
    w.grid.setCurrentIndex(w.model.visible_index("b"))
    qtbot.keyClick(w.grid,Qt.Key.Key_Space)
    qtbot.keyClick(w.grid,Qt.Key.Key_Space)
    assert calls==[("b",True)]
    w.grid.keepRequested.emit("b")
    assert calls[-1]==("b",False)
    w.close()


def test_queue_skips_resolved_and_missing_rows():
    from otis_culling.desktop.review_order import next_unresolved_id
    from types import SimpleNamespace as N
    # Real helper sees actual record status and disposition.
    def row(action):
        return N(status="OK",workflow_version=3,quality_evidence={"policy_result":{"action":action,"winning":"X"}},
                 decision=N(override=None,auto_keep=True,issues=set()))
    rows={"b":row("keep"),"d":row("review")}
    assert next_unresolved_id(("a","b","c","d"),"a",rows.get)=="d"
    assert next_unresolved_id(("a","b","c","d"),"d",rows.get) is None
    assert next_unresolved_id(("a","b","c","d"),"missing",rows.get) is None


def test_detail_space_on_focused_button_is_idempotent_and_never_activates_button(qtbot,tmp_path):
    a=record(tmp_path,"a","reject")
    calls=[]
    def save(key,keep):
        calls.append((key,keep))
        a.decision.override=keep
        return 1
    dialog=PhotoDetailDialog([a],start_asset_id="a",on_set_decision=save,keep_only_keyboard=True)
    qtbot.addWidget(dialog);dialog.show();dialog.activateWindow()
    qtbot.waitUntil(dialog.isActiveWindow)
    fake_pair=QPushButton("Pair",dialog.panel)
    fake_pair.show()
    activated=[]
    fake_pair.clicked.connect(lambda:activated.append(True))
    fake_pair.setFocus()
    qtbot.keyClick(fake_pair,Qt.Key.Key_Space)
    qtbot.keyClick(fake_pair,Qt.Key.Key_Space)
    assert calls==[("a",True)] and activated==[]
    repeat=QKeyEvent(QKeyEvent.Type.KeyPress,Qt.Key.Key_Space,Qt.KeyboardModifier.NoModifier," ",True,1)
    dialog.keyPressEvent(repeat)
    assert calls==[("a",True)]
    dialog.reject()


def test_review_queue_advances_only_after_success_then_closes(qtbot,tmp_path):
    a,b,c=[record(tmp_path,x) for x in ("a","b","c")]
    b.decision.override=True
    rows={r.asset.asset_id:r for r in (a,b,c)}
    calls=[]
    fail=[True]
    def save(key,keep):
        calls.append((key,keep))
        if fail[0]: return 0
        rows[key].decision.override=keep
        return 1
    dialog=PhotoDetailDialog([a,b,c],start_asset_id="a",on_set_decision=save,
                             keep_only_keyboard=True,review_queue=("a","b","c"))
    qtbot.addWidget(dialog);dialog.show()
    dialog.keep_button.click()
    assert dialog.active_asset_id=="a" and dialog.isVisible()
    fail[0]=False
    dialog.keep_button.click()
    assert dialog.active_asset_id=="c"
    dialog.reject_button.click()
    qtbot.waitUntil(lambda:not dialog.isVisible())
    assert calls==[("a",True),("a",True),("c",False)]


def test_nonreview_detail_does_not_auto_advance_v5(qtbot,tmp_path):
    a,b=[record(tmp_path,x,"reject") for x in ("a","b")]
    dialog=PhotoDetailDialog([a,b],start_asset_id="a",on_set_decision=lambda *_:1,keep_only_keyboard=True)
    qtbot.addWidget(dialog);dialog.show()
    dialog.keep_button.click()
    assert dialog.active_asset_id=="a" and dialog.isVisible()
    dialog.reject()

def test_large_review_space_keeps_only_active_and_failure_stays(qtbot,tmp_path,monkeypatch):
    w=MainWindow(tmp_path/"state",workflow_version=3)
    qtbot.addWidget(w)
    a,b=[record(tmp_path,x,"reject") for x in ("a","b")]
    w.model.replace([a,b])
    w.show();w.activateWindow()
    qtbot.waitUntil(w.isActiveWindow)
    w.grid.setCurrentIndex(w.model.visible_index("a"))
    w.grid.set_display_mode("LARGE")
    page=w.large_review
    calls=[]
    def save(key,keep):
        calls.append((key,keep))
        w.model.find(key).decision.override=keep
        w.model.replace([a,b])
        return 1
    monkeypatch.setattr(w,"set_manual_choice",save)
    page.reject_button.setFocus()
    qtbot.keyClick(page.reject_button,Qt.Key.Key_Space)
    assert calls==[("a",True)] and page.active_asset_id=="a"
    qtbot.keyClick(page.reject_button,Qt.Key.Key_Space)
    assert calls==[("a",True)]
    w.close()


def test_large_review_queue_follows_current_ids_after_refilter(qtbot,tmp_path,monkeypatch):
    w=MainWindow(tmp_path/"state",workflow_version=3)
    qtbot.addWidget(w)
    a,b,c=[record(tmp_path,x) for x in ("a","b","c")]
    rows=[a,b,c]
    w.model.replace(rows)
    w.set_filter("REVIEW")
    w.show()
    w.grid.setCurrentIndex(w.model.visible_index("a"))
    w.grid.set_display_mode("LARGE")
    page=w.large_review
    fail=[True]
    def save(key,keep):
        if fail[0]: return 0
        w.model.find(key).decision.override=keep
        if key=="a": b.decision.override=True
        w.model.replace(rows)
        return 1
    monkeypatch.setattr(w,"set_manual_choice",save)
    page.keep_button.click()
    assert page.active_asset_id=="a"
    fail[0]=False
    page.keep_button.click()
    assert page.active_asset_id=="c"
    page.reject_button.click()
    assert w.grid.display_mode!="LARGE"
    w.close()

def test_explicit_same_choice_does_not_record_twice_v5(qtbot,tmp_path):
    a=record(tmp_path,"a","reject")
    calls=[]
    def save(key,keep):
        calls.append((key,keep))
        a.decision.override=keep
        return 1
    dialog=PhotoDetailDialog([a],start_asset_id="a",on_set_decision=save,keep_only_keyboard=True)
    qtbot.addWidget(dialog);dialog.show()
    dialog.keep_button.click()
    dialog.keep_button.click()
    assert calls==[("a",True)]
    dialog.reject()
