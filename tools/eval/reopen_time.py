"""Measure one actual first history viewport in a fresh, cloned QA process."""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import sqlite3
import sys
import time


ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from tools import qa_v5 as qa
from tools.eval.run_folder import regular_path, safe_relative, terminal_status


@dataclass(frozen=True)
class ReopenRequest:
    profile: Path
    output: Path
    parent: Path
    parent_receipt_sha: str
    parent_result_sha: str
    parent_profile_digest: str
    run_id: str
    source: Path
    expected_count: int
    full_album: bool
    timeout_ms: int


def _manifest_members(campaign, data, folder):
    # The parent's wrapper already verified source bytes. Here only inspect the
    # allowlist metadata. Reopening checks actual visible originals separately.
    full_album = folder == regular_path(data["album"])
    if full_album:
        records = data["album_manifest"]
    else:
        if folder.name != "images" or folder.parent.parent != campaign / "subsets":
            raise ValueError("parent source is outside the campaign album and verified subsets")
        qa.safe_name(folder.parent.name)
        manifest = qa.read_json(regular_path(folder.parent / "SUBSET.json"))
        records = manifest["records"]
        allowed = {record["path"]: record for record in data["album_manifest"] + data["extra_three_manifest"]}
        if (manifest.get("schema") != 1 or manifest.get("campaign_digest") != data["manifest_digest"]
                or manifest.get("digest") != qa.json_digest(records)
                or any(allowed.get(record["path"]) != record for record in records)):
            raise ValueError("parent subset does not match its campaign manifest")
    members = {safe_relative(record["relative_path"]).as_posix(): record for record in records}
    if not members or len(members) != len(records):
        raise ValueError("empty or duplicate parent membership")
    return members, full_album and len(members) == 844


def parse_args(argv, *, env=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--timeout-ms", type=int, default=30_000)
    args = parser.parse_args(argv)
    if not 1 <= args.timeout_ms <= 120_000:
        raise ValueError("timeout outside 1–120000 ms")
    env = os.environ if env is None else env
    campaign = qa.assert_campaign_path(args.campaign)
    data = qa.load_campaign(campaign)
    qa.validate_campaign_membership(data)
    run = regular_path(env.get("OTIS_QA_RUN", ""))
    if (regular_path(env.get("OTIS_QA_CAMPAIGN", "")) != campaign or run.parent != campaign / "runs"
            or not run.is_dir()):
        raise ValueError("not the current isolated QA wrapper run")
    qa.safe_name(run.name)
    profile = qa.validate_profile_arg(campaign, run, regular_path(args.profile))
    if profile != regular_path(env.get("OTIS_QA_PROFILE", "")) or not profile.is_dir():
        raise ValueError("profile is not owned by this QA run")
    for key, expected in (("LOCALAPPDATA", profile / "localappdata"), ("APPDATA", profile / "appdata"),
                          ("TEMP", run / "temp"), ("TMP", run / "temp"),
                          ("OTIS_CULLING_MODELS", qa.REPO / "models")):
        if regular_path(env.get(key, "")) != expected.resolve():
            raise ValueError(f"unsafe QA environment: {key}")
    output = regular_path(run / "reopen-time.json")
    if output.exists():
        raise ValueError("history timing output must be new")
    parent_name = env.get("OTIS_QA_PARENT")
    if not parent_name or parent_name == run.name:
        raise ValueError("the wrapper must clone a verified standard cold profile")
    identity = qa.current_identity(data)
    parent, receipt = qa.parent_profile(campaign, parent_name, identity)
    receipt_path = regular_path(parent / "receipt.json")
    result_path = regular_path(parent / "result.json")
    receipt_sha, result_sha = qa.digest(receipt_path), qa.digest(result_path)
    profile_digest = receipt["profile_digest"]
    command = receipt.get("argv", [])
    if (receipt_sha != env.get("OTIS_QA_PARENT_RECEIPT_SHA256") or qa.tree_digest(profile) != profile_digest
            or result_sha != receipt.get("result_sha256") or len(command) < 4
            or regular_path(qa.REPO / command[1]) != regular_path(qa.REPO / "tools/eval/run_folder.py")
            or regular_path(command[3]) != result_path):
        raise ValueError("parent receipt, result or cloned profile changed or not produced by run_folder")
    result = qa.read_json(result_path)
    folder = regular_path(result["folder"])
    members, full_album = _manifest_members(campaign, data, folder)
    run_id = result.get("catalog_run_id")
    if (result.get("schema_version") != 1 or result.get("identity") != identity
            or result.get("mode") != "standard" or result.get("run_kind") != "cold"
            or result.get("completion_status") != "COMPLETE" or result.get("clean_close") is not True
            or receipt.get("result_status") != "COMPLETE" or not isinstance(run_id, str) or not run_id
            or receipt.get("catalog_run_id") != run_id or regular_path(qa.REPO / command[2]) != folder
            or result.get("count") != len(members)
            or result.get("membership_digest") != qa.json_digest(sorted(members.items()))
            or terminal_status("COMPLETE", result["rows"], members, closed=True) != "COMPLETE"):
        raise ValueError("parent result is not the verified standard cold pass")
    return ReopenRequest(profile, output, parent, receipt_sha, result_sha, profile_digest,
                         run_id, folder, len(members), full_album, args.timeout_ms)


def _validate_catalog(profile, run_id, source, count):
    catalog = regular_path(profile / "sessions-v3.db")
    with closing(sqlite3.connect(catalog.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        entry = db.execute("SELECT source_root,raw_root,total FROM session_catalog WHERE run_id=?", (run_id,)).fetchone()
        photos = db.execute("SELECT COUNT(*) FROM run_photo_snapshots WHERE run_id=?", (run_id,)).fetchone()[0]
    if (entry is None or not entry[0] or regular_path(entry[0]) != source or entry[1] is not None
            or entry[2] != count or count <= 0 or photos != count):
        raise ValueError("cloned catalog does not contain the verified run snapshot")


def _wait_for(condition, timeout_ms):
    from PySide6.QtCore import QEventLoop, QTimer

    if condition():
        return True
    loop = QEventLoop()
    polling, deadline = QTimer(), QTimer()
    polling.timeout.connect(lambda: loop.quit() if condition() else None)
    deadline.setSingleShot(True)
    deadline.timeout.connect(loop.quit)
    polling.start(5)
    deadline.start(timeout_ms)
    loop.exec()
    polling.stop()
    deadline.stop()
    return condition()


def _select_visible_photo(grid, visible):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    model = grid.model()
    for row in range(model.rowCount()):
        index = model.index(row, 0)
        if model.get(index).asset.asset_id not in visible:
            continue
        bounds = grid.visualRect(index).intersected(grid.viewport().rect())
        if bounds.isEmpty():
            continue
        point = bounds.center()
        if grid.indexAt(point) != index or grid._hit_card_action(index, point) not in (None, "select"):
            continue
        grid.clearSelection()
        QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=point)
        return index in grid.selectedIndexes()
    return False


def measure(profile, run_id, source, expected_count, *, timeout_ms):
    """Exercise the production history async load, real paint and a single selection."""
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtWidgets import QApplication
    from otis_culling.app import MainWindow
    from otis_culling.core import disposition

    _validate_catalog(profile, run_id, source, expected_count)
    if QApplication.instance() is not None:
        raise ValueError("history measurement requires a fresh QApplication process")
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    report = {"completion_status": "FAILED", "catalog_run_id": run_id, "row_count": expected_count,
              "qt_platform": app.platformName(), "analysis_started": False, "selection_verified": False}
    window = MainWindow(profile, workflow_version=3)
    try:
        entry = next(item for item in window.session_catalog.list_runs() if item.run_id == run_id)
        window.show()
        if not _wait_for(lambda: window.isVisible() and window.windowHandle().isExposed(), timeout_ms):
            raise TimeoutError("fresh app window was never exposed")
        generation = window._history_generation + 1
        report["requested_generation"] = generation
        painted_ids = set()
        ready = []

        def painted(actual_generation, painted_items):
            if actual_generation == generation:
                painted_ids.update(key for key, has_pixels in painted_items if has_pixels)

        def viewport_ready(actual_run, actual_generation):
            if actual_run == run_id and actual_generation == generation and not ready:
                ready.append((time.perf_counter(), painted_ids.copy()))

        window.grid.historyViewportPainted.connect(painted)
        window.history_ready.connect(viewport_ready)
        started = time.perf_counter()
        window.reopen_history_entry(entry)
        if not _wait_for(lambda: bool(ready) or bool(window.last_error), timeout_ms):
            raise TimeoutError("matching first history viewport was not ready")
        if not ready or window.last_error:
            raise RuntimeError(window.last_error or "history failed before viewport ready")
        ready_at, paint = ready[0]
        visible = set(window.grid.history_visible_ids())
        model = window.model
        active_filter = model.active_filter
        # The history snapshot holds every photo; the V3 grid opens on a single
        # outcome category. Verify the displayed IDs independently of the grid's index.
        expected_ids = {row.asset.asset_id for row in model.analyses
                        if active_filter == "ALL" or disposition(row).upper() == active_filter}
        displayed_count = model.rowCount()
        displayed_ids = {model.index(i, 0).data(Qt.ItemDataRole.UserRole) for i in range(displayed_count)}
        projection_matches = (active_filter in {"ALL", "KEEP", "REVIEW", "REJECT"}
                              and model.issue_filter == "ANY" and displayed_count == len(expected_ids)
                              and displayed_ids == expected_ids)
        report.update(backing_row_count=len(model.analyses), displayed_row_count=displayed_count,
                      expected_displayed_row_count=len(expected_ids), active_filter=active_filter,
                      projection_matches=projection_matches)
        report.update(ready_generation=generation, viewport_ready_seconds=ready_at - started,
                      visible_card_count=len(visible), painted_card_count=len(visible & paint),
                      viewport_size=[window.grid.viewport().width(), window.grid.viewport().height()])
        if (window._history_loading or not window.grid.isEnabled() or not window.grid.isVisible() or
                window._active_catalog_run_id != run_id or window._history_generation != generation or
                len(model.analyses) != expected_count or not projection_matches or not visible or
                window._history_stale_ids or not visible.issubset(displayed_ids & paint)):
            raise RuntimeError("history ready did not include verified painted pixels across the first viewport")
        report["selection_verified"] = _select_visible_photo(window.grid, visible)
        if not report["selection_verified"] or window._analysis_worker is not None:
            raise RuntimeError("the first history viewport was not actionable without analysis")
        report.update(completion_status="COMPLETE", usable_seconds=time.perf_counter() - started)
    except (OSError, RuntimeError, StopIteration, ValueError) as exc:
        report["completion_status"] = "READY_TIMEOUT" if isinstance(exc, TimeoutError) else "FAILED"
        report["error"] = str(exc)
    finally:
        report["analysis_started"] = window._analysis_worker is not None
        closing_at = time.perf_counter()
        window.close()
        report["clean_close"] = _wait_for(
            lambda: window._review_history_closed and not window.isVisible()
            and not window._active_workers(include_source_card=True), timeout_ms,
        )
        report["close_seconds"] = time.perf_counter() - closing_at
        if report["clean_close"]:
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        else:
            report["completion_status"] = "EXIT_TIMEOUT"
    return report


def main(argv=None):
    try:
        request = parse_args(sys.argv[1:] if argv is None else argv)
        report = measure(request.profile, request.run_id, request.source, request.expected_count,
                         timeout_ms=request.timeout_ms)
        parent_unchanged = (qa.digest(request.parent / "receipt.json") == request.parent_receipt_sha
                            and qa.digest(request.parent / "result.json") == request.parent_result_sha
                            and qa.tree_digest(request.parent / "profile") == request.parent_profile_digest)
        if not parent_unchanged:
            report["completion_status"] = "PARENT_CHANGED"
        complete = report["completion_status"] == "COMPLETE"
        under_target = complete and report["usable_seconds"] < 3
        report.update(schema_version=1, parent_run=request.parent.name, profile=str(request.profile),
                      parent_unchanged=parent_unchanged, target_seconds=3,
                      scope="approved_844" if request.full_album else "verified_subset",
                      target_status=("PASS" if under_target else "FAIL") if request.full_album else "NOT_APPLICABLE")
        qa.atomic_json(request.output, report)
        print(f"{report['completion_status']}: {request.output}", flush=True)
        return 0 if complete and (not request.full_album or under_target) else 1
    except (KeyError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
        print(f"History timing rejected: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
