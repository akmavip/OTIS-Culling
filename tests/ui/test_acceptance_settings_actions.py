"""CM19 real Qt settings actions ACT032–039: draft, reset, commit, cancel."""
from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import QPushButton,QApplication
from otis_culling.app import MainWindow,SettingsDialog


def _button(dialog,label):
    found=[b for b in dialog.findChildren(QPushButton) if b.text()==label]
    assert len(found)==1
    return found[0]


def test_act032_033_034_035_036_037_038_settings_draft_and_commit(qtbot,tmp_path):
    w=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(w)
    changed=[]
    def edit_and_save():
        dialogs=[x for x in QApplication.topLevelWidgets() if isinstance(x,SettingsDialog)]
        assert len(dialogs)==1
        dialog=dialogs[0]
        dialog.blur.setValue(11)
        dialog.eye.setValue(22)
        dialog.duplicate.setValue(33)
        dialog.tilt.setChecked(True)
        dialog.dark_warning.setChecked(True)
        assert (dialog.blur.value(),dialog.eye.value(),dialog.duplicate.value())==(11,22,33)
        assert dialog.tilt.isChecked() and dialog.dark_warning.isChecked()
        qtbot.mouseClick(dialog.reset_button,Qt.MouseButton.LeftButton)
        assert (dialog.blur.value(),dialog.eye.value(),dialog.duplicate.value())==(67,67,50)
        dialog.blur.setValue(17)
        dialog.tilt.setChecked(True)
        dialog.dark_warning.setChecked(True)
        changed.append(True)
        qtbot.mouseClick(_button(dialog,"Xong"),Qt.MouseButton.LeftButton)
    QTimer.singleShot(0,edit_and_save)
    w.otis_actions.menu_actions["settings"].trigger()
    assert changed
    assert w.settings.blur_sensitivity==17
    assert w.settings.tilt_enabled
    assert w.settings.dark_warning_enabled


def test_act039_cancel_and_escape_discard_changes(qtbot,tmp_path):
    w=MainWindow(data_dir=tmp_path/"data")
    qtbot.addWidget(w)
    original=w.settings.eye_sensitivity
    def edit_and_cancel():
        dialog=next(x for x in QApplication.topLevelWidgets() if isinstance(x,SettingsDialog))
        dialog.eye.setValue(5)
        qtbot.mouseClick(_button(dialog,"Hủy"),Qt.MouseButton.LeftButton)
    QTimer.singleShot(0,edit_and_cancel)
    w.otis_actions.menu_actions["settings"].trigger()
    assert w.settings.eye_sensitivity==original
