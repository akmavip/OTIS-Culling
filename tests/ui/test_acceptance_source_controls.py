"""CM19 real Qt ACT001–007/065/066, sandbox photo copies only."""
from pathlib import Path
from PIL import Image
from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import QPushButton,QFileDialog,QApplication
from otis_culling.app import MainWindow,SettingsDialog


def _photos(root:Path):
    root.mkdir()
    Image.new("RGB",(90,80),(60,120,190)).save(root/"DSC0001.jpg")
    Image.new("RGB",(90,80),(90,100,160)).save(root/"DSC0002.jpg")
    return {p.name:p.read_bytes() for p in root.iterdir()}


def _button(w,text):
    matches=[button for button in w.findChildren(QPushButton)
             if button.text()==text]
    assert len(matches)==1, text
    return matches[0]


def test_act001_002_003_004_065_choose_both_roots_and_switch_mode(qtbot,monkeypatch,tmp_path):
    jpg=tmp_path/"JPG"
    before=_photos(jpg)
    raw=tmp_path/"RAW"
    raw.mkdir()
    (raw/"DSC0001.cr3").write_bytes(b"synthetic unsupported RAW - never delete")
    original_raw=(raw/"DSC0001.cr3").read_bytes()
    w=MainWindow(data_dir=tmp_path/"appdata")
    qtbot.addWidget(w)
    monkeypatch.setattr(QFileDialog,"getExistingDirectory",
                        lambda parent,title,*args: str(raw) if "RAW" in title else str(jpg))
    qtbot.mouseClick(_button(w,"Duyệt thư mục…"),Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda:w.preview_complete,timeout=15000)
    assert w.source_folder==jpg
    assert w.model.rowCount()==2
    assert not w.analysis_finished
    qtbot.mouseClick(w.raw_folder_button,Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda:w.preview_complete and
                    w._preview_worker is not None and not w._preview_worker.isRunning(),
                    timeout=15000)
    assert w.raw_folder==raw
    w.mode.setCurrentIndex(1)
    qtbot.waitUntil(lambda:w.preview_complete and w.settings.source_mode=="RAW_ONLY",
                    timeout=15000)
    w.mode.setCurrentIndex(0)
    qtbot.waitUntil(lambda:w.preview_complete and w.settings.source_mode=="JPG_PLUS_RAW",
                    timeout=15000)
    assert {p.name:p.read_bytes() for p in jpg.iterdir()}==before
    assert (raw/"DSC0001.cr3").read_bytes()==original_raw


def test_act005_007_066_analyze_buttons_process_real_jpegs(qtbot,tmp_path):
    root=tmp_path/"photos"
    originals=_photos(root)
    w=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(w)
    w.set_source_folder(root)
    qtbot.waitUntil(lambda:w.preview_complete,timeout=15000)
    qtbot.mouseClick(w.analyze_button,Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda:w.analysis_finished,timeout=30000)
    assert len(w.model.analyses)==2
    assert w.progress_bar.value()==100
    qtbot.mouseClick(w.rescan_button,Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda:w.analysis_finished,timeout=30000)
    assert w.progress_bar.value()==100
    assert {p.name:p.read_bytes() for p in root.iterdir()}==originals


def test_act006_settings_button_opens_real_dialog_and_cancel_is_non_destructive(qtbot,tmp_path):
    w=MainWindow(data_dir=tmp_path/"store")
    qtbot.addWidget(w)
    baseline=w.settings.blur_sensitivity
    seen=[]
    def close_popup():
        dialogs=[x for x in QApplication.topLevelWidgets()
                 if isinstance(x,SettingsDialog)]
        if dialogs:
            seen.append(dialogs[0].windowTitle())
            dialogs[0].reject()
    QTimer.singleShot(80,close_popup)
    w.otis_actions.menu_actions["settings"].trigger()
    assert seen
    assert w.settings.blur_sensitivity==baseline
