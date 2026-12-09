"""Live lanes retry missing pixels without blocking analysis or publishing stale work."""
from dataclasses import replace
from io import BytesIO
import os
from threading import Event

from PIL import Image
from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.media.thumbnail_service import ThumbnailService
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.workflows.cancel import CancelToken
from otis_culling.workflows.events import RunPhase


def record(tmp_path, name="a", color="red", *, companions=()):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    path = source / (name + ".bmp")
    Image.new("RGB", (960, 640), color).save(path)
    return PhotoAnalysis(
        PhotoAsset(name, path, source, path.name, width=960, height=640,
                   media_type="OTHER", companions=tuple(companions)),
        PhotoDecision(name), status="OK",
        source_fingerprints=capture_source_fingerprints((path, *companions)),
    )


def window_for(qtbot, tmp_path, monkeypatch, records):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "cache"))
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.source_folder = records[0].asset.root
    window.preview_complete = True
    window._preview_assets = [item.asset for item in records]
    window._live_generation = 7
    window._live_run_id = "live-test-7"
    window.model.replace(records)
    window.live_lanes.start("live-test-7", 7)
    window.live_lanes.load_results(records, run_id="live-test-7", generation=7)
    window.live_lanes.setVisible(True)
    window.live_progress.phase(RunPhase.ANALYZING, total=100)
    window.show()
    return window


def stop_window(window, qtbot):
    window.close()
    qtbot.waitUntil(lambda: not window._active_workers(), timeout=6000)
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=6000)


def block_first_decode(monkeypatch, asset_id="a"):
    entered, release = Event(), Event()
    original = ThumbnailService.get
    threads = []

    def gated(service, asset, *args, **kwargs):
        threads.append(QThread.currentThread())
        if asset.asset_id == asset_id and not entered.is_set():
            entered.set()
            release.wait(5)
        return original(service, asset, *args, **kwargs)

    monkeypatch.setattr(ThumbnailService, "get", gated)
    return entered, release, threads


def test_missing_live_thumbnail_retries_source_at_512_off_the_gui_thread(qtbot, tmp_path, monkeypatch):
    item = record(tmp_path)
    window = window_for(qtbot, tmp_path, monkeypatch, [item])
    entered, release, threads = block_first_decode(monkeypatch)
    ticks = []
    timer = QTimer(window)
    timer.setInterval(5)
    timer.timeout.connect(lambda: ticks.append(True))
    timer.start()
    before = item.asset.path.read_bytes()
    try:
        assert window.live_lanes.hover_photo("a")
        assert window.live_lanes.preview_label.pixmap().isNull()
        qtbot.waitUntil(entered.is_set, timeout=2500)
        qtbot.wait(50)
        assert ticks, "retry blocked the Qt event loop"
        assert threads[0] is not QApplication.instance().thread()
        assert not item.thumbnail_png
        release.set()
        qtbot.waitUntil(lambda: bool(item.thumbnail_png), timeout=6000)
        image = QImage.fromData(item.thumbnail_png, "PNG")
        assert image.width() == 512 and image.height() <= 512
        assert image.pixelColor(0, 0).red() > 250
        assert not window.live_lanes.preview_label.pixmap().isNull()
        assert item.asset.path.read_bytes() == before
    finally:
        release.set()
        timer.stop()
        stop_window(window, qtbot)


def test_new_hover_wins_over_an_older_inflight_preview(qtbot, tmp_path, monkeypatch):
    red, blue = record(tmp_path), record(tmp_path, "b", "blue")
    window = window_for(qtbot, tmp_path, monkeypatch, [red, blue])
    entered, release, _ = block_first_decode(monkeypatch)
    try:
        window.live_lanes.hover_photo("a")
        qtbot.waitUntil(entered.is_set, timeout=2500)
        window.live_lanes.hover_photo("b")
        release.set()
        qtbot.waitUntil(lambda: bool(blue.thumbnail_png), timeout=6000)
        frame = window.live_lanes.preview_label.pixmap().toImage()
        assert frame.pixelColor(0, 0).blue() > 250
        assert not red.thumbnail_png, "obsolete hover result was published"
    finally:
        release.set()
        stop_window(window, qtbot)


def test_source_generation_change_discards_older_preview_of_same_asset_id(qtbot, tmp_path, monkeypatch):
    old = record(tmp_path)
    window = window_for(qtbot, tmp_path, monkeypatch, [old])
    entered, release, _ = block_first_decode(monkeypatch)
    try:
        window.live_lanes.hover_photo("a")
        qtbot.waitUntil(entered.is_set, timeout=2500)
        replacement_root = tmp_path / "replacement"
        replacement_root.mkdir()
        fresh = record(replacement_root, color="blue")
        window._discard_analysis_events()
        window.source_folder = fresh.asset.root
        window._live_run_id = "replacement-run"
        window.model.replace([fresh])
        window.live_lanes.start("replacement-run", window._live_generation)
        window.live_lanes.push(fresh, run_id="replacement-run", generation=window._live_generation)
        window.live_lanes.hover_photo("a")
        release.set()
        qtbot.waitUntil(lambda: bool(fresh.thumbnail_png), timeout=6000)
        qtbot.wait(30)
        assert window.model.find("a") is fresh
        assert window.live_lanes.preview_label.pixmap().toImage().pixelColor(0, 0).blue() > 250
        assert not old.thumbnail_png
    finally:
        release.set()
        stop_window(window, qtbot)


def test_missing_preview_does_not_bind_changed_companion_to_saved_analysis(qtbot, tmp_path, monkeypatch):
    companion = tmp_path / "a.xmp"
    companion.write_bytes(b"original")
    item = record(tmp_path, companions=(companion,))
    stamp = companion.stat()
    companion.write_bytes(b"replaced")
    os.utime(companion, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert companion.stat().st_size == stamp.st_size
    window = window_for(qtbot, tmp_path, monkeypatch, [item])
    try:
        window.live_lanes.hover_photo("a")
        qtbot.waitUntil(lambda: "đã thay đổi" in window.live_lanes.preview_label.text(), timeout=6000)
        assert not item.thumbnail_png
        assert window.live_lanes.preview_label.pixmap().isNull()
        assert item.source_fingerprints[str(companion)]["sha256"] != capture_source_fingerprints((companion,))[str(companion)]["sha256"]
    finally:
        stop_window(window, qtbot)


def test_closing_main_window_waits_for_the_live_preview_worker(qtbot, tmp_path, monkeypatch):
    item = record(tmp_path)
    window = window_for(qtbot, tmp_path, monkeypatch, [item])
    entered, release, _ = block_first_decode(monkeypatch)
    try:
        window.live_lanes.hover_photo("a")
        qtbot.waitUntil(entered.is_set, timeout=2500)
        window.close()
        assert window._close_pending and not window._review_history_closed
        assert window.isVisible() and window._active_workers()
        release.set()
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=6000)
        assert not window._active_workers()
        assert not item.thumbnail_png, "closed-window callback published pixels"
    finally:
        release.set()
        stop_window(window, qtbot)


def test_cached_live_preview_stays_available_without_source_io(qtbot, tmp_path, monkeypatch):
    item = record(tmp_path, color="blue")
    cache = BytesIO()
    Image.new("RGB", (240, 160), "blue").save(cache, format="PNG")
    item.thumbnail_png = cache.getvalue()
    item.asset.path.unlink()
    window = window_for(qtbot, tmp_path, monkeypatch, [item])
    try:
        window.live_lanes.hover_photo("a")
        qtbot.wait(40)
        assert window.live_lanes.preview_label.pixmap().toImage().pixelColor(0, 0).blue() > 250
        assert not window._active_workers()
        assert not item.asset.path.exists()
    finally:
        stop_window(window, qtbot)


class LiveProducer(QThread):
    photo = Signal(object)
    progress = Signal(int, int)

    def __init__(self, window, template):
        super().__init__(window)
        self.template = template
        self.cancel_token = CancelToken()
        self.run_generation = window._live_generation
        self.is_paused = False
        self.source_roots = (window.source_folder, window.raw_folder)

    def run(self):
        index = 1
        while not self.isInterruptionRequested() and not self.cancel_token.is_cancelled():
            asset_id = "arriving-" + str(index)
            self.photo.emit(replace(self.template, asset=replace(self.template.asset, asset_id=asset_id),
                                    decision=PhotoDecision(asset_id)))
            self.progress.emit(min(index, 99), 100)
            index += 1
            self.msleep(25)


def test_empty_lane_and_photo_open_keep_live_phase_and_counts_advancing(qtbot, tmp_path, monkeypatch):
    item = record(tmp_path)
    cache = BytesIO()
    Image.new("RGB", (240, 160), "red").save(cache, format="PNG")
    item.thumbnail_png = cache.getvalue()
    window = window_for(qtbot, tmp_path, monkeypatch, [item])
    worker = LiveProducer(window, item)
    window._analysis_worker = worker
    worker.photo.connect(window._analysis_live_photo)
    worker.progress.connect(window._analysis_progress)
    worker.start()
    observed = []
    try:
        qtbot.waitUntil(lambda: window.live_analyzed_count > 0)
        window.live_lanes.hover_photo("a")
        qtbot.mouseClick(window.live_lanes.lane_buttons["EYES_CLOSED"], Qt.MouseButton.LeftButton)
        assert window.live_lanes.empty_label.isVisible()
        assert window.live_lanes.preview_label.pixmap().isNull(), "empty lane retained another lane's photo"
        prior_count = window.live_analyzed_count
        qtbot.waitUntil(lambda: window.live_analyzed_count > prior_count)
        assert worker.isRunning() and not worker.cancel_token.is_cancelled()
        qtbot.mouseClick(window.live_lanes.lane_buttons["ANY"], Qt.MouseButton.LeftButton)
        window.live_lanes.photo_list.setCurrentRow(0)
        before_count, before_percent = window.live_analyzed_count, window.progress_bar.value()

        def inspect_and_close():
            dialog = QApplication.activeModalWidget()
            observed.append((getattr(dialog, "active_asset_id", None),
                             window.live_analyzed_count, window.progress_bar.value()))
            if dialog is not None:
                dialog.reject()

        QTimer.singleShot(180, inspect_and_close)
        qtbot.keyClick(window.live_lanes.photo_list, Qt.Key.Key_Return)
        assert observed and observed[0][0] == "a"
        assert observed[0][1] > before_count and observed[0][2] > before_percent
        assert worker.isRunning() and not worker.cancel_token.is_cancelled()
    finally:
        worker.cancel_token.cancel()
        worker.requestInterruption()
        worker.wait(5000)
        stop_window(window, qtbot)


def test_analysis_starts_once_while_first_visible_raw_card_is_blocked(qtbot, monkeypatch, tmp_path):
    import numpy as np
    from otis_culling import app

    source = tmp_path / "album"
    source.mkdir()
    for n in range(100):
        (source / f"{n:03}.dng").write_bytes(b"raw fixture")
    (source / "broken.jpg").write_bytes(b"damaged")
    (source / "000.xmp").write_bytes(b"xmp")
    decoding, release, analysis_gate = Event(), Event(), Event()
    opened, runs = [], []

    def decode(path, max_side):
        opened.append(path)
        decoding.set()
        release.wait(5)
        return np.zeros((16, 16, 3), dtype=np.uint8)

    def analyze(worker):
        runs.append(worker)
        analysis_gate.wait(5)

    monkeypatch.setattr(app, "load_rgb", decode)
    monkeypatch.setattr(app.AnalysisWorker, "run", analyze)
    window = MainWindow(data_dir=tmp_path / "state")
    qtbot.addWidget(window)
    window.show()
    window.set_source_folder(source)
    try:
        qtbot.waitUntil(decoding.is_set, timeout=5000)
        assert window.analyze_button.isEnabled()
        assert len(window._preview_assets) == len(window.model.analyses) == 101
        visible_paths = {record.asset.path for i, record in enumerate(window.model.analyses)
                         if window.grid.visualRect(window.model.index(i, 0)).intersects(window.grid.viewport().rect())}
        assert len(opened) == 1 and set(opened) <= visible_paths
        qtbot.mouseClick(window.analyze_button, Qt.MouseButton.LeftButton)
        window.start_analysis()
        qtbot.waitUntil(lambda: len(runs) == 1)
        item = next(r for r in window.model.analyses if r.asset.path == opened[0])
        scored = replace(item, status="OK", thumbnail_png=b"engine thumbnail")
        window._analysis_live_photo(scored)
        release.set()
        qtbot.waitUntil(lambda: window._card_worker is None)
        assert window.model.find(item.asset.asset_id) is scored
        assert scored.thumbnail_png == b"engine thumbnail"
        assert len(opened) == 1
    finally:
        release.set()
        analysis_gate.set()
        stop_window(window, qtbot)
