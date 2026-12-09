"""CM11: real double-click action uses navigation capable detail viewer."""
from pathlib import Path
from PIL import Image
from PySide6.QtWidgets import QDialog

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.detail_dialog import PhotoDetailDialog


def test_main_window_detail_action_uses_same_filtered_models(qtbot,monkeypatch,tmp_path):
    source=tmp_path/"a.jpg"
    Image.new("RGB",(300,200)).save(source)
    record=PhotoAnalysis(PhotoAsset("a",source,tmp_path,"a.jpg"),
                         PhotoDecision("a"),status="OK")
    window=MainWindow(data_dir=tmp_path/"cache")
    qtbot.addWidget(window)
    window.model.replace([record])
    captured=[]
    monkeypatch.setattr(QDialog,"exec",lambda self: None)
    monkeypatch.setattr(PhotoDetailDialog,"exec",
                        lambda self: captured.append((self.active_asset_id,len(self.records))))
    window.open_photo("a")
    assert captured==[("a",1)]
    window.close()
