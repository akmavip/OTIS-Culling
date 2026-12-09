"""Replay one saved studio session and exercise the review filters on a private copy."""
import argparse
from collections import Counter
from contextlib import closing
from hashlib import file_digest
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from PySide6.QtCore import QEventLoop
from PySide6.QtWidgets import QApplication
from otis_culling.app import MainWindow


def file_hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def verify(database, album, run_id):
    from otis_culling.core import needs_review, record_outcome
    app = QApplication.instance() or QApplication([])
    with TemporaryDirectory(prefix="otis-verify-review-") as temporary:
        profile = Path(temporary)
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as source:
            old = source.execute("SELECT total, kept, rejected, source_root FROM session_catalog WHERE run_id=?",
                                 (run_id,)).fetchone()
            assert old is not None and Path(old[3]).resolve() == album.resolve()
            before = dict(source.execute("SELECT asset_id, payload_json FROM run_photo_snapshots WHERE run_id=?",
                                         (run_id,)))
            with closing(sqlite3.connect(profile / "sessions-v3.db")) as destination:
                source.backup(destination)
        window = MainWindow(data_dir=profile, workflow_version=3)
        try:
            window.show()
            entry, records, _ = window.session_catalog.load_run_snapshot(run_id)
            assert old[0] == len(records) == len(before)
            for record in records:
                original = json.loads(before[record.asset.asset_id])
                assert original["decision"]["override"] is record.decision.override
                file = record.asset.path
                assert file.is_relative_to(album) and file_hash(file) == original["primary"]["analysis_fingerprint"]["sha256"]
            window.reopen_history_entry(entry)
            deadline = monotonic() + 240
            while window._active_workers() and monotonic() < deadline:
                app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)
                sleep(.012)
            assert not window._active_workers()
            outcomes = {"ALL": list(records), "KEEP": [], "REJECT": [], "REVIEW": []}
            for record in records:
                verdict = record_outcome(record)
                if verdict is True:
                    outcomes["KEEP"].append(record)
                elif verdict is False:
                    outcomes["REJECT"].append(record)
                elif needs_review(record):
                    outcomes["REVIEW"].append(record)
            assert (entry.kept, entry.rejected) == (len(outcomes["KEEP"]), len(outcomes["REJECT"]))
            actual = {}
            for bucket, members in outcomes.items():
                window.set_filter(bucket)
                counts = {}
                for code in ("ANY", "BLUR", "EYES_CLOSED", "DUPLICATE"):
                    if code != "ANY":
                        shown = int(window.issue_buttons[code].text().rsplit(" ", 1)[-1])
                    window.set_issue_filter(code)
                    wanted = {r.asset.asset_id for r in members if r.decision.matches_review_issue(code)}
                    model = window.model
                    visible = {model.get(model.index(i, 0)).asset.asset_id for i in range(model.rowCount())}
                    assert visible == wanted, (bucket, code, len(visible), len(wanted))
                    if code != "ANY":
                        assert shown == len(visible), (bucket, code, shown, len(visible))
                    counts[code] = len(visible)
                actual[bucket] = counts
            return dict(stored_counts_before=dict(zip(("total","kept","rejected"), old[:3])),
                        tab_filter_rows=actual, source_digests_verified=len(records),
                        unchanged_overrides=sum(r.decision.override is not None for r in records),
                        requires_review=[r.asset.relative_path for r in outcomes["REVIEW"]],
                        issues=dict(Counter(i for r in records for i in r.decision.issues)))
        finally:
            window.close()
            deadline = monotonic() + 60
            while window.isVisible() and monotonic() < deadline:
                app.processEvents()
                sleep(.012)
            app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--album", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.database, args.album, args.run_id)
    args.report.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k:v for k,v in result.items() if k != "requires_review"}))
