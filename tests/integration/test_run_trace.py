"""CM13 run diagnostics are read-only and report only explicitly linked evidence."""
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.review_controller import ReviewHistory
from otis_culling.diagnostics.reports import DiagnosticService
from otis_culling.diagnostics.run_trace import collect_run_trace
from otis_culling.engine import PhotoAnalysis
from otis_culling.storage.session_catalog import SessionCatalog
from otis_culling.transfers.journal import TransferJournal


def record(root):
    path = root / "private-client.jpg"
    path.write_bytes(b"fixture")
    item = PhotoAnalysis(PhotoAsset("private-client.jpg", path, root, path.name),
                         PhotoDecision("private-client.jpg"))
    item.face_evidence = {"model_provider": "CPU", "model_sha256": "a" * 64,
                          "preprocess_version": "face-v1", "review_only": True,
                          "embedding": ["private-vector"]}
    item.diagnostics = ["IMAGE_READ_FAILED:OSError:private-client.jpg token=bad-token"]
    return item


def test_committed_run_isolation_and_safe_export(tmp_path):
    catalog = SessionCatalog(tmp_path / "catalog.sqlite")
    history = ReviewHistory(catalog.db_path, connection=catalog.connection)
    item = record(tmp_path)
    def save():
        return catalog.record_run(tmp_path, None, source_mode="JPG_ONLY", records=[item]).run_id
    first, second = save(), save()
    history.record_many([(item.asset.asset_id, None, False)], run_id=first)
    history.record_many([(item.asset.asset_id, None, True)], run_id=second)
    history.record_many([("legacy-record", None, True)])
    item.face_evidence["model_provider"] = "OTHER"
    journals = tmp_path / "transfer_journals"
    for tx, owner in (("one", first), ("two", second), ("legacy", None)):
        journal = TransferJournal(journals, tx)
        journal.append("PREPARED", extra={"run_id": owner})
        journal.append("COMMITTED", member="private-client.jpg", extra={"password": "leaked-value"})
    (journals / "transactions.sqlite3").write_bytes(b"deliberately corrupt summary")
    before = {p: p.read_bytes() for p in journals.rglob("*") if p.is_file()}
    catalog.connection.execute("BEGIN")
    history.record_many([("not-committed", None, True)], run_id=first)
    try:
        report = collect_run_trace(catalog, first, tmp_path, [item])
    finally:
        catalog.connection.rollback()
    assert report["run_id"] == first and report["scope"] == "saved_run"
    row, = report["analysis"]
    assert row["model"] == {"model_provider": "CPU", "model_sha256": "a" * 64,
                             "preprocess_version": "face-v1", "review_only": True}
    assert row["diagnostic_codes"] == ["IMAGE_READ_FAILED"]
    event, = report["manual_decisions"]
    assert event["before"] is None and event["after"] is False and event["applied"]
    assert row["asset_ref"] == event["asset_ref"]
    assert "at" not in event
    assert [stage["stage"] for stage in report["transfer_stages"]] == ["PREPARED", "COMMITTED"]
    assert all("at" in stage for stage in report["transfer_stages"])
    assert before == {p: p.read_bytes() for p in journals.rglob("*") if p.is_file()}
    for ext in ("json", "csv"):
        out = tmp_path / ("trace." + ext)
        getattr(DiagnosticService(), "export_" + ext)(out, run_id=first, details={"trace": report})
        body = out.read_text(encoding="utf-8-sig")
        assert first in body and "IMAGE_READ_FAILED" in body
        for private in ("private-client", "private-vector", "bad-token", "leaked-value", second):
            assert private not in body
    catalog.close()


def test_missing_saved_run_and_live_scope_are_distinct(tmp_path):
    item = record(tmp_path)
    catalog = SessionCatalog(tmp_path / "catalog.sqlite")
    missing = collect_run_trace(catalog, "absent-run", tmp_path, [item])
    assert missing["scope"] == "unknown_run" and not missing["analysis"]
    assert not missing["manual_decisions"] and not missing["transfer_stages"]
    live = collect_run_trace(catalog, None, tmp_path, [item])
    assert live["scope"] == "live_unlinked" and live["run_id"] is None
    assert len(live["analysis"]) == 1 and not live["manual_decisions"]
    assert not (tmp_path / "transfer_journals").exists()
    catalog.close()


def test_limit_and_damaged_journal_are_visible_without_repair(tmp_path):
    catalog = SessionCatalog(tmp_path / "catalog.sqlite")
    history = ReviewHistory(catalog.db_path, connection=catalog.connection)
    item = record(tmp_path)
    run = catalog.record_run(tmp_path, None, source_mode="JPG_ONLY", records=[item]).run_id
    history.record_many([(item.asset.asset_id, None, False)], run_id=run)
    history.record_many([(item.asset.asset_id, False, True)], run_id=run)
    journals = tmp_path / "transfer_journals"
    journal = TransferJournal(journals, "ok")
    journal.append("PREPARED", extra={"run_id": run})
    journal.append("COMMITTED")
    broken = TransferJournal(journals, "broken")
    broken.append("PREPARED", extra={"run_id": run})
    with broken.path.open("ab") as f:
        f.write(b"not-json\n")
    before = broken.path.read_bytes()
    partial = collect_run_trace(catalog, run, tmp_path, [], limit=1)
    assert len(partial["manual_decisions"]) == 1
    assert len(partial["transfer_stages"]) <= 1
    assert "manual_decisions" in partial["incomplete"]
    report = collect_run_trace(catalog, run, tmp_path, [])
    assert "transfer_journals" in report["incomplete"]
    assert broken.path.read_bytes() == before
    catalog.close()


def test_conflicting_and_oversized_logs_never_supply_linked_stages(tmp_path):
    catalog = SessionCatalog(tmp_path / "catalog.sqlite")
    item = record(tmp_path)
    run = catalog.record_run(tmp_path, None, source_mode="JPG_ONLY", records=[item]).run_id
    journals = tmp_path / "transfer_journals"
    journal = TransferJournal(journals, "mixed")
    journal.append("PREPARED", extra={"run_id": run})
    journal.append("PUBLISHED")
    journal.append("PREPARED", extra={"run_id": "different-run"})
    large = TransferJournal(journals, "large")
    large.append("PREPARED", extra={"run_id": run})
    with large.path.open("ab") as stream:
        stream.write(b" " * (2 * 1024 * 1024 + 1))
    report = collect_run_trace(catalog, run, tmp_path, [], limit=12)
    assert report["transfer_stages"] == []
    assert "transfer_journals" in report["incomplete"]
    catalog.close()
