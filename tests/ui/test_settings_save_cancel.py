"""CM10: cancel discards draft, accepted settings reclassify existing metrics."""
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from otis_culling.app import MainWindow, SettingsDialog
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis


def _record(name,sharpness):
    path=Path("C:/temp")/(name+".jpg")
    item=PhotoAnalysis(PhotoAsset(name,path,Path("C:/temp"),path.name,captured_at=100.0),
                       PhotoDecision(name),status="OK")
    item.phash=b"\x00"*32
    item.color_signature=(20.,30.,40.,1.,2.,3.)
    item.sharpness=sharpness
    return item


def _find_dialog():
    return next(w for w in QApplication.topLevelWidgets()
                if isinstance(w,SettingsDialog))


def test_settings_cancel_keeps_defaults(qtbot,tmp_path):
    window=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(window)
    def cancel():
        dialog=_find_dialog()
        dialog.duplicate.setValue(0)
        dialog.reject()
    QTimer.singleShot(0,cancel)
    window.open_settings()
    assert window.settings.duplicate_sensitivity==50


def test_settings_accept_reclassifies_without_photo_decode(qtbot,tmp_path):
    window=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(window)
    original=[_record("a",2),_record("b",1)]
    window.model.replace(original)
    window.analysis_finished=True
    def save():
        dialog=_find_dialog()
        dialog.duplicate.setValue(0)
        dialog.accept()
    QTimer.singleShot(0,save)
    window.open_settings()
    assert window.settings.duplicate_sensitivity==0
    assert window.model.rowCount()==2
    assert all(x.decision.is_kept for x in window.model.analyses)
    assert all("DUPLICATE" not in x.decision.issues
               for x in window.model.analyses)
