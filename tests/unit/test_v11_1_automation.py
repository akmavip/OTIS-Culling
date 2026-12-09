"""Focused V11.1 scenario/isolation checks; no Qt or owner data."""
import os
from pathlib import Path

import pytest

from otis_culling.desktop import offscreen_automation as automation
from otis_culling.desktop.offscreen_automation import (
    TelemetryPublisher, isolate, prepare_run, validate_scenario, write_json,
)


def scenario(*steps, run_id="qa"):
    return {"run_id": run_id, "timeout_seconds": 30, "steps": list(steps)}


def test_scenario_allowlist():
    value = scenario({"action": "profile", "id": "otis", "mode": "less_review"},
                     {"action": "analyze", "fresh": True, "expected_count": 844})
    assert validate_scenario(value) == value
    for step in ({"action": "exec", "code": "pass"},
                 {"action": "snapshot", "path": "outside"},
                 {"action": "source", "mode": "jpg", "path": "relative"},
                 {"action": "filter", "key": "ANY", "included": True},
                 {"action": "analyze", "fresh": 1},
                 {"action": "analyze", "fresh": True, "expected_count": True},
                 {"action": "edit_profile", "params": {"x": float("nan")}}):
        with pytest.raises(ValueError):
            validate_scenario(scenario(step))
    with pytest.raises(ValueError):
        validate_scenario(scenario({"action": "snapshot"}, run_id="../escape"))


def test_unique_run_scope(tmp_path):
    source = tmp_path / "album"
    source.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    value = scenario({"action": "source", "mode": "jpg", "path": str(source)})
    root = prepare_run(value, repo)
    assert root == repo / "build" / "v11.1-runs" / "qa"
    with pytest.raises(FileExistsError):
        prepare_run(value, repo)
    with pytest.raises(ValueError, match="SOURCE_OVERLAPS"):
        prepare_run(scenario({"action": "source", "mode": "jpg", "path": str(repo)},
                             run_id="other"), repo)
    assert list(source.iterdir()) == []


def test_isolation(monkeypatch, tmp_path):
    for key in ("OTIS_CULLING_MODELS", "OTIS_CULLING_FACE_LANDMARKER",
                "OTIS_CULLING_BLINKCNN", "OTIS_CULLING_GROUP_MODE",
                "OTIS_CULLING_ENABLE_FACE_RESEARCH"):
        monkeypatch.delenv(key, raising=False)
    for key in ("LOCALAPPDATA", "APPDATA", "QT_QPA_PLATFORM", "OTIS_CULLING_TIMING_LOG"):
        monkeypatch.setenv(key, "baseline")
    data = isolate(tmp_path)
    assert data == tmp_path / "localappdata" / "OTIS_CULLING"
    assert os.environ["LOCALAPPDATA"] == str(data.parent)
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"
    assert Path(os.environ["OTIS_CULLING_TIMING_LOG"]).parent == tmp_path



def test_telemetry_io_failure_is_nonfatal(monkeypatch, tmp_path):
    original = automation.write_json
    publisher = TelemetryPublisher(tmp_path)
    progress = tmp_path / "progress.json"
    write_json(progress, {"processed": 1})

    def deny_progress(path, value):
        if path == progress:
            raise PermissionError("simulated sharing violation")
        return original(path, value)

    monkeypatch.setattr(automation, "write_json", deny_progress)
    assert not publisher.publish("progress.json", {"processed": 2})
    assert automation.read_json(progress) == {"processed": 1}
    assert publisher.publish("report.json", {"state": "RUNNING"})
    assert publisher.health["failures"] == {"progress.json": 1}
    monkeypatch.setattr(automation, "write_json", original)
    assert publisher.publish("progress.json", {"processed": 3})
    assert automation.read_json(progress) == {"processed": 3}


@pytest.mark.skipif(os.name != "nt", reason="Windows sharing semantics")
def test_telemetry_windows_lock_and_terminal_receipt(tmp_path):
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                       wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel32.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL

    publisher = TelemetryPublisher(tmp_path)
    progress, report = tmp_path / "progress.json", tmp_path / "report.json"
    write_json(progress, {"processed": 1})
    write_json(report, {"state": "RUNNING"})
    handles = []
    try:
        for path in (progress, report):
            # GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, no SHARE_DELETE.
            handle = create(str(path), 0x80000000, 3, None, 3, 0x80, None)
            if handle == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            handles.append(handle)
        assert not publisher.publish("progress.json", {"processed": 2})
        assert automation.read_json(progress) == {"processed": 1}
        terminal = {"state": "PASS", "clean_close": True,
                    "telemetry": publisher.health}
        assert publisher.terminal(terminal)
        assert automation.read_json(report) == {"state": "RUNNING"}
        saved = automation.read_json(tmp_path / "report-final.json")
        assert saved["state"] == "PASS"
        assert saved["clean_close"] is True
        assert saved["telemetry"]["failures"] == {
            "progress.json": 1, "report.json": 1}
    finally:
        for handle in handles:
            close(handle)
    assert publisher.publish("progress.json", {"processed": 3})
    assert automation.read_json(progress) == {"processed": 3}


def test_terminal_evidence_failure_is_not_success(monkeypatch, tmp_path):
    publisher = TelemetryPublisher(tmp_path)

    def unavailable(path, value):
        raise OSError("disk unavailable")

    monkeypatch.setattr(automation, "write_json", unavailable)
    assert not publisher.terminal({"state": "PASS", "clean_close": True})
    assert publisher.health["failures"] == {
        "report.json": 1, "report-final.json": 1}
    assert not (tmp_path / "report-final.json").exists()
