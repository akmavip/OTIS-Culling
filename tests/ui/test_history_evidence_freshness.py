"""History must never overlay saved eye measurements on replacement source bytes."""
import os

from PIL import Image
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QDialog

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.desktop.detail_dialog import PhotoDetailDialog
from otis_culling.desktop.history_dialog import HistoryDialog
from otis_culling.engine import PhotoAnalysis
from otis_culling.sources.fingerprints import capture_source_fingerprints


def make_history(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "isolated-cache"))
    source = tmp_path / "source"
    source.mkdir()
    photo = source / "frame.bmp"
    Image.new("RGB", (96, 64), "red").save(photo)
    record = PhotoAnalysis(
        PhotoAsset("frame", photo, source, photo.name, width=96, height=64, media_type="OTHER"),
        PhotoDecision("frame", issues={"EYES_CLOSED"}, override=False, group_id="g", machine_rank=2),
        face_regions=[(.1, .1, .3, .3)], face_count=1,
        face_evidence={
            "face_observations": [{
                "validity": "VALID",
                "eye_regions": {"left": (.14, .18, .05, .03)},
            }],
        },
        source_fingerprints=capture_source_fingerprints((photo,)),
    )
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    entry = window.session_catalog.record_run(source, None, source_mode="JPG_PLUS_RAW", records=[record])

    def choose_history(dialog):
        dialog.selected_entry = entry
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(HistoryDialog, "exec", choose_history)
    return window, photo, entry


def replace_with_blue(photo):
    before = photo.stat()
    Image.new("RGB", (96, 64), "blue").save(photo)
    os.utime(photo, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert (photo.stat().st_size, photo.stat().st_mtime_ns) == (before.st_size, before.st_mtime_ns)


def wait_preview(window, qtbot):
    qtbot.waitUntil(lambda: window._history_preview_worker is None
                    or not window._history_preview_worker.isRunning(), timeout=10000)
    # Flush queued per-photo slots after the native worker has exited.
    qtbot.wait(20)


def test_opening_history_after_source_replacement_keeps_saved_identity_and_blocks_new_pixels(
    qtbot, tmp_path, monkeypatch,
):
    window, photo, entry = make_history(qtbot, tmp_path, monkeypatch)
    replace_with_blue(photo)
    window.open_history()
    wait_preview(window, qtbot)
    current = window.model.find("frame")
    assert (current.decision.override, current.decision.group_id, current.decision.machine_rank) == (False, "g", 2)
    assert not current.thumbnail_png, "replacement bytes were published into the old decision snapshot"
    assert not current.face_regions
    assert "METRICS_CACHE_STALE_REANALYZE" in current.diagnostics
    saved, = window.session_catalog.load_run(entry.run_id)
    assert saved.face_regions == [(.1, .1, .3, .3)]
    assert saved.source_fingerprints != capture_source_fingerprints((photo,))


def test_history_detail_does_not_reload_later_replacement_source(
    qtbot, tmp_path, monkeypatch,
):
    window, photo, _ = make_history(qtbot, tmp_path, monkeypatch)
    window.open_history()
    wait_preview(window, qtbot)
    png = window.model.find("frame").thumbnail_png
    assert QImage.fromData(png, "PNG").pixelColor(0, 0).red() > 250

    replace_with_blue(photo)
    previews = []

    def inspect(dialog):
        qtbot.waitUntil(lambda: getattr(dialog, "_verified_worker", None) is None, timeout=10000)
        frame = dialog._preview_pixmap.toImage()
        blue = frame.pixelColor(0, 0).blue() if not frame.isNull() else 0
        previews.append((blue, tuple(dialog.rendered_face_rectangles)))
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(PhotoDetailDialog, "exec", inspect)
    window.open_issue_evidence("frame", "EYES_CLOSED")
    assert all(blue < 250 or not rectangles for blue, rectangles in previews), (
        "saved face rectangles were applied to the later replacement's blue pixels"
    )

def test_verified_detail_keeps_measured_regions_on_matching_pixels_and_abstains_after_edit(
    qtbot, tmp_path, monkeypatch,
):
    window, photo, entry = make_history(qtbot, tmp_path, monkeypatch)
    [record] = window.session_catalog.load_run(entry.run_id)
    unchanged = PhotoDetailDialog([record], start_asset_id="frame", focus_issue="EYES_CLOSED")
    qtbot.addWidget(unchanged)
    qtbot.waitUntil(lambda: unchanged._verified_worker is None, timeout=10000)
    assert unchanged.rendered_face_rectangles
    assert unchanged._preview_pixmap.toImage().pixelColor(0, 0).red() > 250

    replace_with_blue(photo)
    changed = PhotoDetailDialog([record], start_asset_id="frame", focus_issue="EYES_CLOSED")
    qtbot.addWidget(changed)
    qtbot.waitUntil(lambda: changed._verified_worker is None, timeout=10000)
    assert changed._preview_pixmap.isNull() and not changed.rendered_face_rectangles
    assert "đã thay đổi" in changed.image_label.text()
    assert (record.decision.group_id, record.decision.machine_rank, record.decision.override) == ("g", 2, False)

def test_closing_detail_waits_for_native_preview_to_cancel(qtbot, tmp_path, monkeypatch):
    from threading import Event
    from otis_culling.desktop import detail_dialog as detail_module
    from otis_culling.sources.fingerprints import FingerprintCancelled

    window, _, entry = make_history(qtbot, tmp_path, monkeypatch)
    [record] = window.session_catalog.load_run(entry.run_id)
    entered = Event()
    release = Event()

    def blocked(_record, _decode, *, should_cancel):
        entered.set()
        while not should_cancel() and not release.wait(.01):
            pass
        raise FingerprintCancelled()

    monkeypatch.setattr(detail_module, "verified_source_preview", blocked)
    dialog = PhotoDetailDialog([record], start_asset_id="frame")
    qtbot.addWidget(dialog)
    dialog.show()
    try:
        qtbot.waitUntil(entered.is_set)
        with qtbot.waitSignal(dialog.finished, timeout=5000):
            dialog.reject()
        assert dialog._verified_worker is None and not dialog.isVisible()
    finally:
        release.set()
        if dialog._verified_worker is not None:
            dialog._verified_worker.requestInterruption()
            assert dialog._verified_worker.wait(5000)
