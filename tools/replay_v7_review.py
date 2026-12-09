"""Replay V7 against the immutable six-row snapshot using product consumers."""
import argparse
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from hashlib import file_digest
import json
import os
from pathlib import Path
from shutil import copyfile

from otis_culling.core import disposition
from otis_culling.culling.decision_policy import evaluate
from otis_culling.culling.review_quota import apply_review_quota
from otis_culling.culling.scenes import KEY, resolve_set, stage_related_choices
from otis_culling.desktop.review_controller import ReviewHistory
from otis_culling.desktop.review_filters import ReviewFilterIndex
from otis_culling.desktop.review_order import next_unresolved_id
from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
from otis_culling.storage.session_catalog import SessionCatalog
from otis_culling.storage.transactions import atomic_write

TARGETS = {"DSC02590.JPG", "DSC02592.JPG", "DSC02593.JPG", "DSC02596.JPG", "DSC02597.JPG"}
CONTROL = "DSC01229.JPG"
WINNER = "DSC02592.JPG"
FIXTURE_SHA256 = "e5da6b061c3b16771be5476adaf6b8caab9a6acab6b4bc10842bdf529b00ee5b"
CATEGORIES = ("keep", "reject", "review")


def sha256(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def verify_fixture(path, run_id):
    try:
        manifest = json.loads(path.with_name("manifest.json").read_text(encoding="utf-8-sig"))
        assert sha256(path) == manifest["fixture_sha256"] == FIXTURE_SHA256, "DB hash"
        assert manifest["source_run"] == run_id
        assert set(manifest["subset"]) == TARGETS and manifest["control"] == CONTROL
        entry, records, settings = SessionCatalog.load_run_snapshot_readonly(path, run_id)
        assert len(records) == 6 and {r.asset.path.name for r in records} == TARGETS | {CONTROL}
        fingerprints = {}
        for row in targets(records):
            source = row.asset.path
            saved = row.source_fingerprints[str(source)]
            before = source.stat()
            digest = sha256(source)
            after = source.stat()
            assert before.st_size == after.st_size == saved["size_bytes"], source.name
            assert before.st_mtime_ns == after.st_mtime_ns == saved["mtime_ns"], source.name
            assert digest == saved["sha256"], source.name
            fingerprints[source.name] = dict(sha256=digest, size=after.st_size, mtime_ns=after.st_mtime_ns)
    except (AssertionError, OSError, KeyError, ValueError) as exc:
        raise RuntimeError(f"FIXTURE_DRIFT: {exc}") from exc
    return entry, records, settings, fingerprints


def targets(records):
    return sorted((r for r in records if r.asset.path.name in TARGETS), key=lambda r: r.asset.path.name)


def counts(records):
    counter = Counter(disposition(r) for r in records)
    return tuple(counter[key] for key in CATEGORIES)


def control_signature(records):
    control = next(r for r in records if r.asset.path.name == CONTROL)
    return control.decision, disposition(control), control.quality_evidence


def stage_manual(catalog, run_id, records, changes, *, conflict_id=None):
    current = {r.asset.asset_id: r for r in records}
    revisions = {asset_id: current[asset_id].decision.revision for asset_id, _ in changes}
    manual = set(revisions)
    staged = [replace(current[key], decision=replace(current[key].decision, override=value,
                      revision=revisions[key] + 1)) for key, value in changes]
    staged = stage_related_choices(records, staged)
    for row in staged:
        if row.asset.asset_id not in revisions:
            revisions[row.asset.asset_id] = row.decision.revision
            row.decision.revision += 1
    if conflict_id is not None:
        # Fail at a later row inside the actual product transaction.
        assert staged[1].asset.asset_id == conflict_id
        revisions[conflict_id] += 1
    catalog.update_decisions(run_id, staged, expected_revisions=revisions, manual_review=True,
                             manual_asset_ids=manual)
    replacements = {r.asset.asset_id: r for r in staged}
    return [replacements.get(r.asset.asset_id, r) for r in records], staged


def replay_manual(input_db, output, run_id, originals):
    control = deepcopy(control_signature(originals))
    ids = [r.asset.asset_id for r in originals]
    queue = tuple(r.asset.asset_id for r in targets(originals))
    results = []
    for case, target in enumerate(targets(originals)):
        db_path = output / f"manual-{case}.db"
        copyfile(input_db, db_path)
        catalog = SessionCatalog(db_path)
        db = catalog.connection
        try:
            history = ReviewHistory(db_path, connection=db)
            records = list(catalog.load_run(run_id))
            index = ReviewFilterIndex()
            for row in records:
                index.update(row)

            def check(expected, manual_keeps):
                assert counts(targets(records)) == expected, target.asset.path.name
                assert control_signature(records) == control
                assert {r.asset.asset_id for r in targets(records) if r.decision.override is True} == manual_keeps
                assert not any(r.decision.override is False for r in targets(records))
                total = counts(records)
                assert tuple(index.counts[key.upper()]["ANY"] for key in CATEGORIES) == total
                current = {r.asset.asset_id: r for r in records}
                unresolved = next_unresolved_id(queue, target.asset.asset_id, current.get)
                remaining = queue[queue.index(target.asset.asset_id) + 1:]
                expected_next = remaining[0] if expected[2] and remaining else None
                assert unresolved == expected_next, (target.asset.path.name, unresolved, expected_next)
                stored_entry, reopened, _ = SessionCatalog.load_run_snapshot_readonly(db_path, run_id)
                assert (stored_entry.kept, stored_entry.rejected, stored_entry.review_count) == total
                assert counts(targets(reopened)) == expected and control_signature(reopened) == control
                assert {r.asset.asset_id for r in targets(reopened) if r.decision.override is True} == manual_keeps
                assert not any(r.decision.override is False for r in targets(reopened))

            def change(operation):
                with atomic_write(db):
                    edits = operation()
                    edits = [edits] if isinstance(edits, tuple) else edits
                    updated, staged = stage_manual(catalog, run_id, records, edits)
                records[:] = updated
                for row in staged:
                    index.update(row)

            def keep(*asset_ids):
                history.record_many([(key, None, True) for key in asset_ids],
                                    run_id=run_id, legacy_asset_ids=ids)
                return [(key, True) for key in asset_ids]

            aid = target.asset.asset_id
            check((0, 0, 5), set())
            if case == 0:
                other = next(key for key in queue if key != aid)
                before = tuple(db.iterdump())
                try:
                    with atomic_write(db):
                        stage_manual(catalog, run_id, records, keep(aid, other), conflict_id=other)
                except ValueError as exc:
                    assert str(exc) == "Quyết định đã thay đổi. Hãy mở lại phiên để làm mới."
                else:
                    raise AssertionError("expected product revision conflict")
                assert tuple(db.iterdump()) == before, "ledger and snapshots must roll back together"
            change(lambda: keep(aid))
            check((1, 4, 0), {aid})
            change(lambda: history.undo(run_id=run_id, legacy_asset_ids=ids))
            check((0, 0, 5), set())
            change(lambda: history.redo(run_id=run_id, legacy_asset_ids=ids))
            check((1, 4, 0), {aid})
            result = dict(target=target.asset.path.name, keep=[1, 4, 0], undo=[0, 0, 5],
                          redo_and_readonly_reopen=[1, 4, 0], queue_and_counters="PASS")
            if case == 0:
                change(lambda: keep(other))
                check((2, 3, 0), {aid, other})
                result.update(rollback="PASS", extra_manual_keep=[2, 3, 0])
            results.append(result)
        finally:
            catalog.close()
    return results


def replay_policy(input_db, output, entry, originals, archived):
    db_path = output / "policy.db"
    copyfile(input_db, db_path)
    rows = deepcopy(targets(originals))
    control = deepcopy(next(r for r in originals if r.asset.path.name == CONTROL))
    original_control = control_signature([control])
    face_measurements = [deepcopy(row.face_evidence) for row in rows]
    initial_issues = [set(row.decision.issues) - {"DUPLICATE", "SAME_MOMENT"} for row in rows]
    settings = snapshot_settings(archived, factory_snapshot("less_review"))

    def check(selected):
        assert counts(selected) == (1, 4, 0), [(r.asset.path.name, disposition(r)) for r in selected]
        winner = next(r for r in selected if disposition(r) == "keep")
        assert winner.asset.path.name == WINNER, winner.asset.path.name
        result = winner.quality_evidence["policy_result"]
        assert (result["raw_action"], result["raw_winning"], result["final_reason"]) == (
            "reject", "EYES_CLOSED", "LESS_REVIEW_BEST_AVAILABLE")
        assert all(r.decision.override is None and "EYES_CLOSED" in r.decision.issues for r in selected)
        assert sum("representative_fallback" in r.quality_evidence[KEY] for r in selected) == 1

    for row in rows:
        evaluate(row, settings)
    apply_review_quota(rows, settings)
    check(rows)
    for row in rows:
        evaluate(row, settings)
    resolve_set(rows)
    for row in rows:
        evaluate(row, settings)
    apply_review_quota(rows, settings)
    check(rows)
    assert [r.face_evidence for r in rows] == face_measurements
    assert [r.decision.issues - {"DUPLICATE", "SAME_MOMENT"} for r in rows] == initial_issues
    assert not any("review_quota" in r.quality_evidence for r in rows)

    winner = next(r for r in rows if r.asset.path.name == WINNER)
    for mode, recipe, action in (
        ("automatic", 1, "reject"), ("standard", 1, "reject"),
        ("cautious", 1, "review"), ("less_review", 0, "review"),
    ):
        switched = deepcopy(winner)
        evaluate(switched, snapshot_settings(archived, factory_snapshot(mode, less_review_policy_version=recipe)))
        assert disposition(switched) == action, (mode, disposition(switched))
        assert switched.quality_evidence["policy_result"]["final_reason"] != "LESS_REVIEW_BEST_AVAILABLE"
    stale = deepcopy(winner)
    stale.quality_evidence["source_requires_reanalysis"] = True
    assert disposition(stale) == "technical"

    catalog = SessionCatalog(db_path)
    try:
        saved = catalog.record_run(entry.source_root, entry.raw_root, source_mode=entry.source_mode,
                                   records=[*rows, control], settings=settings)
    finally:
        catalog.close()
    _, reopened, active = SessionCatalog.load_run_snapshot_readonly(db_path, saved.run_id)
    assert active.decision_policy == settings.decision_policy
    check(targets(reopened))
    assert control_signature(reopened) == original_control
    _, old_rows, old_settings = SessionCatalog.load_run_snapshot_readonly(db_path, entry.run_id)
    assert old_settings.decision_policy == archived.decision_policy
    assert "less_review_policy_version" not in (old_settings.decision_policy or {})
    assert counts(targets(old_rows)) == (0, 0, 5)
    return dict(winner=WINNER, keep_reject_review=[1, 4, 0], all_overrides_none=True,
                warnings_and_measurements_preserved=True, reapplied_and_reopened=True,
                mode_switch_and_stale_source="PASS", archived_run_unchanged=True, control_unchanged=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-db", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--section", choices=("all", "manual", "policy"), required=True)
    args = parser.parse_args()
    output = Path(os.environ["OTIS_QA_RUN"])
    report = {"run_id": args.run_id, "section": args.section, "fixture_sha256": FIXTURE_SHA256,
              "limits": ["Saved evidence only", "No MainWindow._commit_review or GUI",
                         "Transactions and catalog writes use fixture copies"]}
    try:
        entry, records, settings, fingerprints = verify_fixture(args.input_db, args.run_id)
        report["fingerprints"] = fingerprints
        if args.section in {"all", "manual"}:
            report["manual"] = replay_manual(args.input_db, output, args.run_id, records)
        if args.section in {"all", "policy"}:
            report["policy"] = replay_policy(args.input_db, output, entry, records, settings)
        report["status"] = "PASS"
    except Exception as exc:
        report.update(status="FAIL", failure=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        (output / "replay-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
