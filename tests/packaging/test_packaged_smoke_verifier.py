"""The native smoke verifier must reject stale decision/model/copy evidence."""
from hashlib import sha256
import json
from pathlib import Path
import runpy
import sqlite3

import pytest


@pytest.fixture
def fixture_report(tmp_path, monkeypatch):
    tools = Path(__file__).resolve().parents[2] / "tools"
    monkeypatch.syspath_prepend(str(tools))
    module = runpy.run_path(str(tools / "verify_packaged_review.py"))
    verify = module["verify"]
    catalog = tmp_path / "sessions.db"
    export = tmp_path / "export"
    export.mkdir()
    reference = tmp_path / "fixture-reference.json"
    monkeypatch.setitem(verify.__globals__, "FIXTURE_REFERENCE", reference)
    entries = []
    rows = []
    for index in range(6):
        name = f"fixture{index}.raw"
        payload = bytes([index])
        rejected = index == 0
        if not rejected:
            (export / name).write_bytes(payload)
        rows.append({"camera_file": name, "source_sha256": sha256(payload).hexdigest()})
        entries.append({
            "primary": {"relative": name},
            "status": "OK",
            "decision": {"auto_keep": True, "override": False if rejected else None,
                         "revision": 1 if rejected else 0},
            "face_evidence": {"model_sha256": module["MODEL_HASH"], "model_provider": "CPU",
                              "review_only": True, "worker_pid": 1234},
        })
    reference.write_text(json.dumps({"records": rows}), encoding="utf-8")
    with sqlite3.connect(catalog) as db:
        db.execute("CREATE TABLE session_catalog (source_mode TEXT, total INTEGER)")
        db.execute("CREATE TABLE run_photo_snapshots (payload_json TEXT)")
        db.execute("INSERT INTO session_catalog VALUES ('RAW_ONLY', 6)")
        db.executemany(
            "INSERT INTO run_photo_snapshots VALUES (?)",
            [(json.dumps(entry),) for entry in entries],
        )
    return verify, catalog, export, entries


def test_smoke_verifier_checks_durable_review_and_exact_copies(fixture_report):
    verify, catalog, export, _ = fixture_report
    result = verify(catalog, export, cancelled=False)
    assert result["worker_pids"] == [1234]
    assert result["manual_decision"] == {"name": "fixture0.raw", "kept": False, "revision": 1}
    assert len(result["copied_fixture_sha256"]) == 5


def test_smoke_verifier_rejects_wrong_export_or_default_model(fixture_report):
    verify, catalog, export, entries = fixture_report
    path = export / "fixture1.raw"
    path.write_bytes(b"corrupt")
    with pytest.raises(RuntimeError, match="COPY destination"):
        verify(catalog, export, cancelled=False)
    path.write_bytes(b"\x01")
    entries[0]["face_evidence"]["review_only"] = False
    with sqlite3.connect(catalog) as db:
        db.execute("UPDATE run_photo_snapshots SET payload_json=? WHERE rowid=1", (json.dumps(entries[0]),))
    with pytest.raises(RuntimeError, match="review-only model"):
        verify(catalog, export, cancelled=False)


def test_cancelled_smoke_rejects_published_runs_or_exports(fixture_report):
    verify, catalog, export, _ = fixture_report
    with pytest.raises(RuntimeError, match="cancelled session committed"):
        verify(catalog, export, cancelled=True)
    with sqlite3.connect(catalog) as db:
        db.execute("DELETE FROM session_catalog")
        db.execute("DELETE FROM run_photo_snapshots")
    for path in export.iterdir():
        path.unlink()
    assert verify(catalog, export, cancelled=True) == {"completed_runs": 0, "exported_files": 0}
