"""CM13 diagnostic exports are local, omit credentials/bytes."""
import json
from otis_culling.diagnostics.reports import DiagnosticService


def test_report_redacts_sensitive_metadata_and_is_local(tmp_path):
    service=DiagnosticService()
    output=tmp_path/"diagnostic.json"
    service.export_json(output,run_id="run-1",details={
        "status":"MISSING_SOURCE",
        "api_key":"secret-key",
        "password":"do-not-copy",
        "access_token":"token",
        "path":"D:/photos/wedding.jpg",
        "issues":["RAW_UNSUPPORTED"],
    })
    data=json.loads(output.read_text(encoding="utf8"))
    assert data["run_id"]=="run-1"
    assert data["details"]["api_key"]=="[REDACTED]"
    assert data["details"]["password"]=="[REDACTED]"
    assert data["details"]["access_token"]=="[REDACTED]"
    assert data["details"]["path"]=="[REDACTED]"
    assert data["details"]["issues"]==["RAW_UNSUPPORTED"]
    assert b"photo" not in output.read_bytes()


def test_csv_and_json_omit_paths_and_secrets_inside_error_messages(tmp_path):
    import csv

    service = DiagnosticService()
    details = {
        "message": r"PermissionError opening 'D:\private\Album Gia Đình' and token=temporary-secret",
        "summary": "=1+1",
        "photo_bytes": b"private image",
    }
    output = tmp_path / "diagnostic.csv"
    write_csv = getattr(service, "export_csv", None)
    assert callable(write_csv), "Diagnostic reports must support CSV"
    write_csv(output, run_id="fixture-run", details=details)
    service.export_json(tmp_path / "diagnostic.json", run_id="fixture-run", details=details)
    with output.open(encoding="utf-8-sig", newline="") as stream:
        rows = {row["field"]: row for row in csv.DictReader(stream)}
    assert rows["message"]["run_id"] == "fixture-run"
    assert "PermissionError" in rows["message"]["value"]
    assert rows["summary"]["value"] == "'=1+1"
    for path in (output, tmp_path / "diagnostic.json"):
        text = path.read_text(encoding="utf-8-sig")
        assert "Album Gia" not in text and "temporary-secret" not in text
        assert "private image" not in text


def test_json_and_csv_redact_authorization_headers_and_values(tmp_path):
    details = {
        "message": "Worker failed: Authorization: Bearer abc-test.123",
        "error": "Proxy-Authorization: Basic dXNlcjpwYXNz",
        "context": {"Authorization": "unlabelled-credential"},
        "diagnostics": ["Authentication failed with bearer fallback-test_456"],
    }
    for ext in ("json", "csv"):
        output = tmp_path / ("report." + ext)
        getattr(DiagnosticService(), "export_" + ext)(output, run_id="run", details=details)
        text = output.read_text(encoding="utf-8-sig")
        assert "Worker failed" in text
        for sample in ("abc-test.123", "dXNlcjpwYXNz", "unlabelled-credential", "fallback-test_456"):
            assert sample not in text
