"""Read-only, one-run desktop comparison. Use the PYTHONPATH of each release separately."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import tempfile
from time import perf_counter, sleep


def inventory(root):
    hashes = {}
    for item in sorted(root.rglob('*')):
        if item.is_file():
            with item.open('rb') as stream:
                hashes[item.relative_to(root).as_posix()] = hashlib.file_digest(stream, 'sha256').hexdigest()
    return hashes


def disposition(item, core):
    """Use the classifier supplied by the release under test."""
    if hasattr(core, 'record_outcome'):
        choice = core.record_outcome(item)
    elif hasattr(core, 'review_outcome'):
        choice = core.review_outcome(item.status, item.decision)
    elif item.status == 'OK':
        choice = item.decision.is_kept
    else:
        choice = False if item.status == 'UNREADABLE' else None
    if choice is None:
        return choice, 'REVIEW' if item.status == 'OK' else 'UNCLASSIFIED'
    return choice, 'KEEP' if choice else 'REJECT'


def run():
    from PySide6.QtWidgets import QApplication
    from otis_culling import core
    from otis_culling.app import MainWindow

    parser = argparse.ArgumentParser()
    parser.add_argument('release', choices=['v1', 'v2', 'v3'])
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(args.source.resolve()):
        parser.error('Write the QA report outside the source album')
    before = inventory(args.source)
    application = QApplication([])
    with tempfile.TemporaryDirectory(prefix='otis-compare-') as tmp:
        options = {'workflow_version': 3} if args.release == 'v3' else {}
        window = MainWindow(Path(tmp), **options)
        window.show()
        start = perf_counter()
        window.set_source_folder(args.source)
        if args.release == 'v3':
            window.start_analysis()
        ready = first = None
        while not window.analysis_finished:
            application.processEvents()
            elapsed = perf_counter() - start
            if window.last_error or elapsed > 2400:
                raise RuntimeError(window.last_error or 'Album analysis timed out')
            if args.release != 'v3' and ready is None and window.preview_complete:
                ready = elapsed
                window.start_analysis()
            if first is None and window.live_analyzed_count:
                first = elapsed
            sleep(.012)
        final = perf_counter() - start
        rows = []
        for item in window.model.analyses:
            rel = item.quality_evidence.get('burst_v3', {})
            keep, outcome = disposition(item, core)
            rows.append(dict(file=item.asset.relative_path, keep=keep, outcome=outcome,
                             status=item.status, issues=sorted(item.decision.issues),
                             scene=item.decision.group_id, representative=rel.get('representative_name'),
                             grouping=rel.get('state'), eyes=item.eye_status))
        window.close()
        from PySide6.QtCore import QCoreApplication
        QCoreApplication.processEvents()
        counts = Counter(r['outcome'] for r in rows)
        result = dict(release=args.release, files=len(rows), manifest=before,
                      source_hashes_unchanged=before==inventory(args.source),
                      kept=counts['KEEP'], rejected=counts['REJECT'], review=counts['REVIEW'],
                      unclassified=counts['UNCLASSIFIED'],
                      statuses=dict(Counter(r['status'] for r in rows)),
                      eye_states=dict(Counter(r['eyes'] for r in rows)),
                      issue_counts=dict(Counter(k for r in rows for k in r['issues'])),
                      seconds={'ready':ready,'first':first,'done':final}, rows=rows)
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({k:v for k,v in result.items() if k not in ('rows','manifest')}, ensure_ascii=True))


if __name__ == '__main__':
    import multiprocessing
    multiprocessing.freeze_support()
    run()
