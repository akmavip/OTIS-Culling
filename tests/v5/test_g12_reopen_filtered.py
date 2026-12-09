"""A filtered history viewport must agree with its complete catalog snapshot."""
import json
import os
from pathlib import Path
import subprocess
import sys

from PIL import Image
import pytest


def _measure_in_child(profile, run_id, source, fault):
    from unittest.mock import patch

    from otis_culling import app
    from tools.eval import reopen_time

    class ObservedWindow(app.MainWindow):
        def _apply_history_snapshot(self, entry, records, settings):
            if fault == "truncated":
                # Drop a hidden record: the visible KEEP cards still look complete.
                records = [row for row in records if row.asset.asset_id != "reject-b"]
            super()._apply_history_snapshot(entry, records, settings)
            if fault == "wrong-member":
                # Preserve the number of cards, replacing a KEEP with a REJECT.
                wrong = next(i for i, row in enumerate(self.model.analyses)
                             if row.asset.asset_id == "reject-a")
                self.model.visible[-1] = wrong

    with patch.object(app, "MainWindow", ObservedWindow):
        if fault == "missed-click":
            from PySide6.QtTest import QTest

            with patch.object(QTest, "mouseClick", return_value=None):
                return reopen_time.measure(profile, run_id, source, 4, timeout_ms=8000)
        return reopen_time.measure(profile, run_id, source, 4, timeout_ms=8000)


@pytest.mark.parametrize("fault", ["none", "truncated", "wrong-member", "stale", "missed-click"])
def test_mixed_history_validates_backing_projected_rows_and_actionable_paint(tmp_path, fault):
    from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.sources.fingerprints import capture_source_fingerprints
    from otis_culling.storage.session_catalog import SessionCatalog

    profile, source = tmp_path / "profile", tmp_path / "images"
    profile.mkdir()
    source.mkdir()
    records = []
    for name, keep in (("keep-a", True), ("keep-b", True), ("reject-a", False), ("reject-b", False)):
        path = source / (name + ".jpg")
        Image.new("RGB", (96, 64), "blue").save(path)
        asset = PhotoAsset(name, path, source, path.name, width=96, height=64)
        row = PhotoAnalysis(asset, PhotoDecision(name, override=keep), status="OK", workflow_version=3)
        row.source_fingerprints = capture_source_fingerprints((path,))
        records.append(row)
    catalog = SessionCatalog(profile / "sessions-v3.db")
    try:
        entry = catalog.record_run(source, None, source_mode="JPG_PLUS_RAW", records=records,
                                   settings=CullingSettings(workflow_version=3))
    finally:
        catalog.close()
    if fault == "stale":
        Image.new("RGB", (96, 64), "red").save(source / "keep-a.jpg")

    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join((str(root), str(root / "src"))),
               LOCALAPPDATA=str(tmp_path / "local"), APPDATA=str(tmp_path / "roam"),
               USERPROFILE=str(tmp_path))
    child = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(profile),
                            entry.run_id, str(source), fault], cwd=root, env=env,
                           capture_output=True, text=True, timeout=25)
    assert child.returncode == 0, child.stderr + child.stdout
    report = json.loads(child.stdout.splitlines()[-1])
    assert report["clean_close"] and not report["analysis_started"]
    if fault == "none":
        assert report["completion_status"] == "COMPLETE", report
        assert report["backing_row_count"] == 4
        assert report["displayed_row_count"] == report["expected_displayed_row_count"] == 2
        assert report["active_filter"] == "KEEP"
        assert report["painted_card_count"] == report["visible_card_count"] == 2
        assert report["selection_verified"]
    else:
        assert report["completion_status"] == "FAILED", report
        assert not report["selection_verified"]
        if fault == "truncated":
            assert report["backing_row_count"] == 3
        elif fault == "wrong-member":
            assert report["displayed_row_count"] == report["expected_displayed_row_count"] == 2
            assert report["projection_matches"] is False
        elif fault == "missed-click":
            assert report["projection_matches"] and report["painted_card_count"] == 2


if __name__ == "__main__":
    print(json.dumps(_measure_in_child(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), sys.argv[4])))
