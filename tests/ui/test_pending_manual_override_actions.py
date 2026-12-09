"""ACT059/064: pending cards allow explicit manual KEEP and context-menu REJECT.

A manual override is NOT an automatically scored KEEP/REJECT, so pending assets
must remain outside scored counters until inference completes.
"""
from io import BytesIO
from pathlib import Path

from PIL import Image
from PySide6.QtCore import Qt,QPoint,QRect
from PySide6.QtWidgets import QMenu
from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis


def _setup(qtbot,tmp_path):
    root=tmp_path/"source"
    root.mkdir()
    source=root/"pending.jpg"
    Image.new("RGB",(90,75),(130,70,200)).save(source)
    buf=BytesIO()
    Image.open(source).save(buf,format="PNG")
    original=source.read_bytes()
    window=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(window)
    asset=PhotoAsset("pending",source,root,source.name)
    rec=PhotoAnalysis(asset,PhotoDecision("pending"),status="PENDING",
                      thumbnail_png=buf.getvalue())
    window._preview_photo(rec)
    window.resize(1420,900)
    window.show()
    qtbot.wait(40)
    rect=window.grid.visualRect(window.model.index(0,0)).adjusted(3,3,-3,-3)
    inner=QRect(rect.x()+6,rect.y()+6,
                rect.width()-12,min(window.grid.card_delegate.image_height,
                                    rect.height()-44))
    return window,rec,source,original,inner


def test_act059_hover_pending_is_explicit_keep_but_not_scored(qtbot,tmp_path):
    window,rec,source,before,inner=_setup(qtbot,tmp_path)
    qtbot.mouseClick(window.grid.viewport(),Qt.MouseButton.LeftButton,
                     pos=QPoint(inner.x()+40,inner.y()+50))
    assert rec.decision.override is True
    assert rec.decision.is_kept
    assert rec.status=="PENDING"
    assert window.keep_btn.text()=="Đạt 0"
    assert window.rej_btn.text()=="Lỗi 0"
    assert source.read_bytes()==before
    window.close()


def test_act064_pending_right_click_reject_uses_real_qmenu(qtbot,monkeypatch,tmp_path):
    window,rec,source,before,inner=_setup(qtbot,tmp_path)
    menu_calls=[]
    def choose_reject(menu,*args):
        menu_calls.extend(action.text() for action in menu.actions())
        menu.actions()[0].trigger()
    monkeypatch.setattr(QMenu,"popup",choose_reject)
    qtbot.mouseClick(window.grid.viewport(),Qt.MouseButton.RightButton,
                     pos=inner.center())
    assert menu_calls
    assert any("Bỏ" in text for text in menu_calls)
    assert rec.decision.override is False
    assert rec.status=="PENDING"
    assert window.keep_btn.text()=="Đạt 0"
    assert window.rej_btn.text()=="Lỗi 0"
    assert source.read_bytes()==before
    window.close()
