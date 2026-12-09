"""Verify that a v2 catalog and its stored photo decisions survive v3 opening."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile

from otis_culling.storage.session_catalog import SessionCatalog
from otis_culling.storage.workflow_catalog import catalog_for_workflow


def signature(db):
    digest = sha256()
    photos = manual = 0
    for run, asset, payload in db.execute(
            "SELECT run_id,asset_id,payload_json FROM run_photo_snapshots ORDER BY run_id,asset_id"):
        digest.update(json.dumps((run,asset,payload), separators=(',',':')).encode())
        photos += 1
        manual += json.loads(payload)['decision']['override'] is not None
    return photos, manual, digest.hexdigest()


def verify(input_path):
    with tempfile.TemporaryDirectory(prefix='otis-v3-upgrade-') as temp:
        root = Path(temp)
        with closing(sqlite3.connect(input_path.resolve().as_uri()+'?mode=ro', uri=True)) as source:
            with closing(sqlite3.connect(root/'sessions.db')) as snapshot:
                source.backup(snapshot)
                before = signature(snapshot)
        copied = catalog_for_workflow(root, 3)
        catalog = SessionCatalog(copied)
        db = catalog.connection
        try:
            runs = [r[0] for r in db.execute("SELECT run_id FROM session_catalog")]
            loaded = 0
            for run_id in runs:
                entry, rows, settings = catalog.load_run_snapshot(run_id)
                loaded += len(rows)
                assert settings is None or settings.workflow_version == 2
            after = signature(db)
        finally:
            catalog.close()
        assert before == after and loaded == before[0]
        return dict(runs=len(runs), photos=loaded, manual=before[1], same_stored_decisions=True,
                    snapshot_sha256=before[2])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    result=verify(args.input)
    args.output.write_text(json.dumps(result,indent=2),encoding='utf8')
    print(result)
