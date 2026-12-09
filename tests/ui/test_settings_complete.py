"""CM10/13: full scrollable settings, reset, cancel and durable restart."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QScrollArea
from otis_culling.app import MainWindow,SettingsDialog
from otis_culling.core import CullingSettings


def test_scrollable_settings_cover_all_source_fields_and_reset(qtbot):
    source=CullingSettings()
    dialog=SettingsDialog(source)
    qtbot.addWidget(dialog)
    assert isinstance(dialog.scroll,QScrollArea)
    assert dialog.dark_warning.isChecked() is False
    assert dialog.tilt_angle.value()==10
    assert dialog.transfer_mode.currentText()=="MOVE"
    assert dialog.keep_folder.text()=="{tên gốc} da loc"
    assert dialog.reject_folder.text()=="{tên gốc} loi"
    dialog.blur.setValue(89)
    dialog.dark_warning.setChecked(True)
    dialog.tilt_angle.setValue(18)
    dialog.transfer_mode.setCurrentText("COPY")
    dialog.reset_to_defaults()
    assert (dialog.blur.value(),dialog.tilt_angle.value())==(67,10)
    assert dialog.transfer_mode.currentText()=="MOVE"
    assert not dialog.dark_warning.isChecked()
    assert source.blur_sensitivity==67
    dialog.reject()


def test_confirm_updates_full_settings_and_restart_reads_saved_values(qtbot,tmp_path):
    store=tmp_path/"app"
    first=MainWindow(data_dir=store)
    qtbot.addWidget(first)
    def save():
        dialog = next(w for w in QApplication.topLevelWidgets()
                      if isinstance(w, SettingsDialog) and w.isVisible())
        dialog.blur.setValue(42)
        dialog.dark_warning.setChecked(True)
        dialog.keep_folder.setText("{tên gốc} da loc")
        dialog.accept()
    QTimer.singleShot(0, save)
    first.open_settings()
    assert first.settings.blur_sensitivity==42
    assert first.settings.dark_warning_enabled
    first.close()
    second=MainWindow(data_dir=store)
    qtbot.addWidget(second)
    assert second.settings.blur_sensitivity==42
    assert second.settings.dark_warning_enabled
    second.close()


def test_invalid_template_rejected_without_mutating_active(qtbot):
    settings=CullingSettings()
    dialog=SettingsDialog(settings)
    qtbot.addWidget(dialog)
    dialog.keep_folder.setText("../unsafe")
    try:
        dialog.apply()
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid naming template must be rejected")
    assert settings.output_keep_template=="{tên gốc} da loc"
