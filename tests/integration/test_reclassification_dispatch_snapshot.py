"""Settings snapshot isolation and copy cost stay on their intended threads."""
from copy import deepcopy

from PIL import Image
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.desktop.reclassification_worker import ReclassificationWorker
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints


def test_settings_snapshot_copies_nested_measurements_only_off_gui_thread(qtbot, tmp_path):
    source = tmp_path / "photo.bmp"
    Image.new("RGB", (16, 12), "blue").save(source)
    decision = PhotoDecision("photo", override=False, revision=3)
    record = PhotoAnalysis(PhotoAsset("photo", source, tmp_path, source.name), decision)
    record.source_fingerprints = capture_source_fingerprints((source,))
    copied_on = []

    class MeasuredEvidence(dict):
        def __deepcopy__(self, memo):
            copied_on.append(QThread.currentThread() == QApplication.instance().thread())
            return deepcopy(dict(self), memo)

    record.quality_evidence = {"measurement": MeasuredEvidence(value=7)}
    worker = ReclassificationWorker([record], settings=CullingSettings(duplicate_sensitivity=0),
                                    model_paths=(None, None))

    record.asset.path = tmp_path / "unrelated.bmp"
    record.decision.set_manual(True)
    record.decision.issues.add("UNREADABLE")
    record.decision.reason_codes.append("LATER_CHOICE")
    record.diagnostics.append("LATER_DIAGNOSTIC")
    record.face_regions.append((.2, .2, .5, .5))
    record.source_fingerprints.clear()
    record.face_evidence["model_sha256"] = "unrelated"
    record.quality_evidence["later"] = True

    try:
        with qtbot.waitSignal(worker.completed, timeout=5000):
            worker.start()
        result, = worker.updated_records
        assert result.asset.path == source and result.source_fingerprints
        assert result.decision.override is False and result.decision.revision == 3
        assert not result.decision.issues and not result.decision.reason_codes
        assert not result.diagnostics and not result.face_regions and not result.face_evidence
        assert result.quality_evidence == {"measurement": {"value": 7}}
        assert result.quality_evidence["measurement"] is not record.quality_evidence["measurement"]
        assert worker._records == ()
        assert copied_on == [False]
    finally:
        worker.cancel()
        assert worker.wait(5000)


def test_cancelling_verified_preview_stops_at_the_current_pair(qtbot, tmp_path, monkeypatch):
    from test_editorial_moments033 import burst, settings
    from otis_culling.culling import scenes
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    rows = burst(tmp_path, (100,101,102,103))
    for row in rows:
        row.source_fingerprints = capture_source_fingerprints((row.asset.path,))
    worker = ReclassificationWorker(rows, settings=settings(), model_paths=(None, None))
    original = scenes.compare_variants
    seen = []

    def cancel_during_compare(left, right):
        seen.append((left.asset.asset_id, right.asset.asset_id))
        worker.cancel()
        return original(left, right)

    monkeypatch.setattr(scenes, "compare_variants", cancel_during_compare)
    with qtbot.waitSignal(worker.cancelled, timeout=5000):
        worker.start()
    assert len(seen) == 1
    assert not worker.updated_records
