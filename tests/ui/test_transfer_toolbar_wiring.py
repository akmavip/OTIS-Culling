"""CM15: real transfer toolbar opens checked preview, not destructive MOVE."""
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.transfer_dialog import TransferPlanDialog


def test_transfer_toolbar_opens_native_preview_from_completed_run(qtbot,monkeypatch,tmp_path):
    source=tmp_path/"source"
    source.mkdir()
    file=source/"portrait.jpg"
    Image.new("RGB",(100,80)).save(file)
    window=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(window)
    window.source_folder=source
    window.model.replace([
        PhotoAnalysis(PhotoAsset("a",file,source,file.name),
                      PhotoDecision("a"),status="OK")
    ])
    window.analysis_finished=True
    entry = window.session_catalog.record_run(
        source, None, source_mode="JPG_PLUS_RAW", records=window.model.analyses, settings=window.settings
    )
    window._active_catalog_run_id = entry.run_id
    window._refresh_counters()
    opened=[]
    monkeypatch.setattr(QMessageBox,"information",lambda *args: None)
    monkeypatch.setattr(TransferPlanDialog,"exec",
                        lambda self: opened.append((self.source_root,len(self.records))))
    qtbot.mouseClick(window.transfer_button,Qt.MouseButton.LeftButton)
    assert opened==[(source,1)]
    window.close()
