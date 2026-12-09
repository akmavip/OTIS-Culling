"""CM13: native error dashboard with sanitized export and guarded retry."""
import csv
import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QLabel
from otis_culling.app import MainWindow
from otis_culling.desktop.errors_page import ErrorDialog


def test_error_dialog_exposes_code_and_safely_exports(tmp_path,qtbot):
    dialog=ErrorDialog(
        code="SOURCE_SCAN_IO",
        message="Không thể đọc thư mục ảnh.",
        details={"source_path":"C:/private/wedding","api_key":"abc123",
                 "trace":"PermissionError"},
        app_data_dir=tmp_path/"app",
    )
    qtbot.addWidget(dialog)
    assert "SOURCE_SCAN_IO" in dialog.code_label.text()
    output=tmp_path/"error.json"
    assert dialog.export_to(output)
    data=json.loads(output.read_text(encoding="utf8"))
    assert data["details"]["source_path"]=="[REDACTED]"
    assert data["details"]["api_key"]=="[REDACTED]"
    assert data["details"]["trace"]=="PermissionError"
    assert data["run_id"] == "manual-diagnostic"
    dialog.close()


def test_main_window_error_button_opens_native_dashboard(qtbot,monkeypatch,tmp_path):
    window=MainWindow(data_dir=tmp_path/"app")
    qtbot.addWidget(window)
    window._worker_error("Simulated disk read failure")
    calls=[]
    monkeypatch.setattr(ErrorDialog,"exec",lambda self:calls.append(self.code))
    qtbot.mouseClick(window.errors_button,Qt.MouseButton.LeftButton)
    assert calls==["WORKER_ERROR"]
    window.close()


def test_retry_callback_is_user_driven_only(qtbot,tmp_path):
    called=[]
    dialog=ErrorDialog(
        code="SCAN_FAILED",message="Read failed",details={},
        app_data_dir=tmp_path, on_retry=lambda:called.append(True)
    )
    qtbot.addWidget(dialog)
    assert not called
    qtbot.mouseClick(dialog.retry_button,Qt.MouseButton.LeftButton)
    assert called==[True]
    dialog.close()


def test_failed_export_shows_actionable_error_and_allows_retry(qtbot, tmp_path, monkeypatch):
    dialog = ErrorDialog(code="SOURCE_IO", message="Thư mục nguồn bị ngắt",
                         details={}, app_data_dir=tmp_path)
    qtbot.addWidget(dialog)
    dialog.show()
    protected = tmp_path / "report.json"
    protected.write_bytes(b"existing file")
    target = tmp_path / "new-report.json"
    choices = iter((protected, target))
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *args: (str(next(choices)), "JSON"))
    qtbot.mouseClick(dialog.export_button, Qt.MouseButton.LeftButton)
    assert protected.read_bytes() == b"existing file"
    assert any(label.isVisible() and "Không thể lưu" in label.text()
               for label in dialog.findChildren(QLabel))
    assert dialog.isVisible() and dialog.export_button.isEnabled()
    qtbot.mouseClick(dialog.export_button, Qt.MouseButton.LeftButton)
    assert json.loads(target.read_text(encoding="utf-8"))["details"]["code"] == "SOURCE_IO"
    assert all("Không thể lưu" not in label.text() or not label.isVisible()
               for label in dialog.findChildren(QLabel))


def test_error_dialog_native_picker_exports_csv_without_overwriting(qtbot, monkeypatch, tmp_path):
    dialog = ErrorDialog(
        code="SOURCE_SCAN_IO", message="Không thể đọc thư mục ảnh.",
        details={"source_path": r"C:\private\photos", "issues": ["RAW_UNSUPPORTED"]},
        app_data_dir=tmp_path,
    )
    qtbot.addWidget(dialog)
    dialog.show()
    output = tmp_path / "report.csv"
    protected = tmp_path / "existing.csv"
    protected.write_bytes(b"preserve this existing file")
    requested = iter((str(protected), str(output.with_suffix(""))))

    def choose_file(*args):
        assert "CSV (*.csv)" in args[-1]
        return next(requested), "CSV (*.csv)"

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose_file)
    qtbot.mouseClick(dialog.export_button, Qt.MouseButton.LeftButton)
    assert protected.read_bytes() == b"preserve this existing file"
    assert not output.exists()
    qtbot.mouseClick(dialog.export_button, Qt.MouseButton.LeftButton)
    assert output.is_file()
    with output.open(encoding="utf-8-sig", newline="") as stream:
        rows = {row["field"]: row["value"] for row in csv.DictReader(stream)}
    assert rows["code"] == "SOURCE_SCAN_IO"
    assert rows["source_path"] == "[REDACTED]"
    assert rows["issues"] == '["RAW_UNSUPPORTED"]'
    assert "Không thể đọc thư mục ảnh." == rows["message"]


@pytest.mark.parametrize("trace", [
    None, ["legacy message"], {"scope": "live_unlinked", "run_id": "other-run"},
    {"scope": "saved_run", "run_id": 3}, {"scope": "saved_run", "run_id": "  "},
])
def test_unlinked_or_malformed_trace_keeps_manual_envelope(tmp_path, qtbot, trace):
    dialog = ErrorDialog(code="SCAN_FAILED", message="Read failed",
                         details={"trace": trace, "password": "private-value"}, app_data_dir=tmp_path)
    qtbot.addWidget(dialog)
    for ext in ("json", "csv"):
        target = tmp_path / ("report." + ext)
        assert dialog.export_to(target)
        assert "private-value" not in target.read_text(encoding="utf-8-sig")
        if ext == "json":
            data = json.loads(target.read_text(encoding="utf-8"))
            assert data["run_id"] == "manual-diagnostic"
            assert data["details"]["trace"] == trace
        else:
            with target.open(encoding="utf-8-sig", newline="") as stream:
                assert {row["run_id"] for row in csv.DictReader(stream)} == {"manual-diagnostic"}
