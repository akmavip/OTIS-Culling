"""ACT049 requires a successful COPY and a real QDesktopServices folder action."""
from pathlib import Path
from test_transfer_dialog_functional import _snapshot
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.transfer_dialog import TransferPlanDialog


def test_act049_open_destination_only_after_verified_copy(qtbot,monkeypatch,tmp_path):
    src=tmp_path/"source"
    src.mkdir()
    image=src/"DSC1.jpg"
    Image.new("RGB",(64,64),(160,20,80)).save(image)
    original=image.read_bytes()
    rec=PhotoAnalysis(PhotoAsset("id",image,src,image.name),
                      PhotoDecision("id"),status="OK")
    _snapshot(rec, [image])
    dialog=TransferPlanDialog(source_root=src,records=[rec],
                              app_data_dir=tmp_path/"store")
    qtbot.addWidget(dialog)
    dialog.show()
    dest=tmp_path/"destination"
    dialog.destination_edit.setText(str(dest))
    dialog.mode_box.setCurrentText("COPY")
    assert not dialog.open_folder_button.isEnabled()
    assert dialog.preview_plan()
    monkeypatch.setattr(QMessageBox,"question",lambda *args:
                        QMessageBox.StandardButton.Yes)
    assert dialog.confirm_copy()
    qtbot.waitUntil(lambda:dialog.transfer_result is not None,timeout=30000)
    assert dialog.transfer_result.status=="COMMITTED"
    assert dialog.open_folder_button.isEnabled()
    opened=[]
    monkeypatch.setattr(QDesktopServices,"openUrl",
                        lambda url:opened.append(url.toLocalFile()) or True)
    qtbot.mouseClick(dialog.open_folder_button,Qt.MouseButton.LeftButton)
    assert [Path(path) for path in opened]==[dest]
    assert image.read_bytes()==original
    dialog.close()


def test_act049_missing_destination_is_safe_noop(qtbot,monkeypatch,tmp_path):
    src=tmp_path/"source"
    src.mkdir()
    dialog=TransferPlanDialog(source_root=src,records=[],
                              app_data_dir=tmp_path/"store")
    qtbot.addWidget(dialog)
    calls=[]
    monkeypatch.setattr(QDesktopServices,"openUrl",
                        lambda url:calls.append(url) or True)
    assert dialog.open_destination() is False
    assert calls==[]
