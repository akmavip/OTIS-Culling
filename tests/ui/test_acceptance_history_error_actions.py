"""CM19 ACT043 and ACT050–053 real Qt history/error actions."""
import json
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog,QMessageBox
from otis_culling.core import PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.desktop.history_dialog import HistoryDialog
from otis_culling.desktop.errors_page import ErrorDialog
from otis_culling.storage.session_catalog import SessionCatalog
from otis_culling.app import MainWindow


def _session(root):
    source=root/"photos"
    source.mkdir()
    image=source/"photo.jpg"
    Image.new("RGB",(64,64),(80,90,100)).save(image)
    rec=PhotoAnalysis(
        PhotoAsset("a",image,source,image.name),
        PhotoDecision("a"),status="OK"
    )
    catalog=SessionCatalog(root/"app"/"sessions.db")
    catalog.record_run(source,None,source_mode="JPG_PLUS_RAW",records=[rec])
    return catalog,image


def test_act050_051_history_reopen_then_forget_without_deleting_images(qtbot,monkeypatch,tmp_path):
    catalog,image=_session(tmp_path)
    before=image.read_bytes()
    dialog=HistoryDialog(catalog)
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.runs_list.count()==1
    qtbot.mouseClick(dialog.open_button,Qt.MouseButton.LeftButton)
    assert dialog.result()==dialog.DialogCode.Accepted
    assert dialog.selected_entry is not None
    assert image.read_bytes()==before

    again=HistoryDialog(catalog)
    qtbot.addWidget(again)
    again.show()
    monkeypatch.setattr(QMessageBox,"question",
                        lambda *args: QMessageBox.StandardButton.Yes)
    qtbot.mouseClick(again.forget_button,Qt.MouseButton.LeftButton)
    assert again.runs_list.count()==0
    assert image.read_bytes()==before
    again.close()
    catalog.close()


def test_act043_052_053_native_error_retry_dashboard_export(qtbot,monkeypatch,tmp_path):
    output=tmp_path/"diagnostic.json"
    retry=[]
    dialog=ErrorDialog(
        code="SOURCE_IO",message="Không thể đọc ổ ảnh",
        details={"api_key":"secret","source_path":"D:/private",
                 "status":"FAILED"},
        app_data_dir=tmp_path/"data",on_retry=lambda:retry.append(1)
    )
    qtbot.addWidget(dialog)
    dialog.show()
    monkeypatch.setattr(QFileDialog,"getSaveFileName",
                        lambda *args:(str(output),"JSON"))
    qtbot.mouseClick(dialog.export_button,Qt.MouseButton.LeftButton)
    report=json.loads(output.read_text(encoding="utf8"))
    assert report["details"]["api_key"]=="[REDACTED]"
    assert report["details"]["source_path"]=="[REDACTED]"
    qtbot.mouseClick(dialog.retry_button,Qt.MouseButton.LeftButton)
    assert retry==[1]
    dialog.close()

    window=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(window)
    window.last_error="Source failure"
    observed=[]
    monkeypatch.setattr(ErrorDialog,"exec",lambda self:observed.append(self.code))
    qtbot.mouseClick(window.errors_button,Qt.MouseButton.LeftButton)
    assert observed==["WORKER_ERROR"]
