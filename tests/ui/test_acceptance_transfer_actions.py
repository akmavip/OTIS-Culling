"""CM19 ACT044–047: native Qt destination, mode, COPY confirm/cancel and hashes."""
from pathlib import Path
from test_transfer_dialog_functional import _snapshot
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton,QFileDialog,QMessageBox
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.transfer_dialog import TransferPlanDialog


def _setup(qtbot,root):
    source=root/"source"
    source.mkdir()
    jpg=source/"DC1.jpg"
    Image.new("RGB",(120,100),(30,75,150)).save(jpg)
    companions=[]
    for name in ("DC1.cr3","DC1.xmp"):
        file=source/name
        file.write_bytes(b"companion test data "+name.encode())
        companions.append(file)
    before={p.name:p.read_bytes() for p in source.iterdir()}
    asset=PhotoAsset("a",jpg,source,jpg.name,companions=tuple(companions))
    item=PhotoAnalysis(asset,PhotoDecision("a"),status="OK")
    _snapshot(item, [jpg, *companions])
    dialog=TransferPlanDialog(source_root=source,records=[item],
                              app_data_dir=root/"appdata")
    qtbot.addWidget(dialog)
    dialog.show()
    return dialog,source,before


def _click(qtbot,dialog,title):
    buttons=[x for x in dialog.findChildren(QPushButton) if x.accessibleName()==title or x.text()==title]
    assert len(buttons)==1,title
    qtbot.mouseClick(buttons[0],Qt.MouseButton.LeftButton)


def test_act044_045_046_destination_mode_and_confirmed_copy(qtbot,monkeypatch,tmp_path):
    dialog,source,before=_setup(qtbot,tmp_path)
    destination=tmp_path/"outside"
    monkeypatch.setattr(QFileDialog,"getExistingDirectory",lambda *args: str(destination))
    _click(qtbot,dialog,"Chọn thư mục đích")
    assert dialog.destination_edit.text()==str(destination)
    _click(qtbot,dialog,"Kiểm tra và lập kế hoạch")
    assert dialog.plan is None
    assert "MOVE" in dialog.summary_label.text()
    dialog.mode_box.setCurrentText("COPY")
    _click(qtbot,dialog,"Kiểm tra và lập kế hoạch")
    assert dialog.plan is not None
    assert len(dialog.plan.members)==3
    assert not destination.exists()
    monkeypatch.setattr(QMessageBox,"question",
                        lambda *args: QMessageBox.StandardButton.Yes)
    qtbot.mouseClick(dialog.confirm_button,Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda:dialog.transfer_result is not None,timeout=30000)
    assert dialog.transfer_result.status=="COMMITTED"
    for name,payload in before.items():
        assert (source/name).read_bytes()==payload
        assert (destination/name).read_bytes()==payload
    dialog.reject()


def test_act047_cancel_preflight_never_copies_or_deletes(qtbot,tmp_path):
    dialog,source,before=_setup(qtbot,tmp_path)
    destination=tmp_path/"output"
    dialog.destination_edit.setText(str(destination))
    dialog.mode_box.setCurrentText("COPY")
    _click(qtbot,dialog,"Kiểm tra và lập kế hoạch")
    assert dialog.plan is not None
    _click(qtbot,dialog,"Đóng / Hủy kế hoạch")
    assert dialog.plan is None
    assert not destination.exists()
    assert {x.name:x.read_bytes() for x in source.iterdir()}==before
