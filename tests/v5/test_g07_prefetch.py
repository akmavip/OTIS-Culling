"""G7: source-verified bounded prefetch and dialog close ownership."""
from io import BytesIO
from threading import Event

import pytest
from PIL import Image
from PySide6.QtCore import QTimer, QThread
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.photo_grid import PhotoListModel
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.desktop import detail_dialog as detail
from otis_culling.media.thumbnail_service import ThumbnailResult, ThumbnailService


def records(tmp_path, count=5):
    result=[]
    for i in range(count):
        path=tmp_path/f"p{i}.jpg"
        Image.new("RGB",(64,48),(i*30,100,120)).save(path)
        row=PhotoAnalysis(PhotoAsset(str(i),path,tmp_path,path.name),PhotoDecision(str(i)),status="OK")
        row.source_fingerprints=capture_source_fingerprints((path,))
        result.append(row)
    return result


def test_prefetch_reuses_verified_disk_key_and_rejects_changed_source(qtbot,tmp_path,monkeypatch):
    rows=records(tmp_path)
    old=rows[1].asset.path
    calls=[]
    original=ThumbnailService.get
    def track(service,asset,*a,**kw):
        result=original(service,asset,*a,**kw)
        calls.append((asset.asset_id, result.cache_hit, kw.get("decoder_version"),QThread.currentThread()))
        return result
    monkeypatch.setattr(ThumbnailService,"get",track)
    dialog=detail.PhotoDetailDialog(rows,start_asset_id="0",enable_prefetch=True)
    qtbot.addWidget(dialog)
    dialog.show()
    try:
        qtbot.waitUntil(lambda:dialog._prefetch_worker is None and dialog._prefetch_attempted_generation==dialog._frame_generation,timeout=10000)
        prefetched={row[0] for row in calls}
        assert prefetched=={"0","1","2","3"}
        assert all(t is not dialog.thread() for _,_,_,t in calls)
        assert all(version.startswith("verified-detail-v1:") for _,_,version,_ in calls)
        assert dialog._raw_frame.width()==64
        dialog.next_photo()
        qtbot.waitUntil(lambda:dialog._verified_worker is None and dialog._raw_frame.width()==64,timeout=10000)
        assert any(a=="1" and hit for a,hit,_,_ in calls)
        # Same length and timestamp are not proof of content identity.
        import os
        stamp=old.stat()
        content=old.read_bytes()
        old.write_bytes(content[:-1]+bytes([content[-1]^1]))
        os.utime(old,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
        dialog.previous_photo()
        dialog.next_photo()
        qtbot.waitUntil(lambda:dialog._verified_worker is None and dialog._source_stale,timeout=10000)
        assert dialog._raw_frame.isNull()
    finally:
        dialog.reject()
        qtbot.waitUntil(lambda:not dialog.has_pending_workers(),timeout=10000)


@pytest.mark.parametrize("decode_succeeds", [True, False])
def test_gallery_thumbnail_arrival_does_not_cancel_same_jpeg_verification(
        qtbot, tmp_path, monkeypatch, decode_succeeds):
    [record] = records(tmp_path, 1)
    model = PhotoListModel()
    model.replace([record])
    entered, release = Event(), Event()
    original = ThumbnailService.get
    attempts = []

    def controlled_decode(service, asset, *args, **kwargs):
        attempts.append(asset.asset_id)
        if len(attempts) == 1:
            entered.set()
            assert release.wait(8)
        if decode_succeeds:
            return original(service, asset, *args, **kwargs)
        return ThumbnailResult(None, None, False, "THUMBNAIL_UNAVAILABLE")

    monkeypatch.setattr(ThumbnailService, "get", controlled_decode)
    dialog = detail.PhotoDetailDialog([record], start_asset_id="0", review_model=model)
    qtbot.addWidget(dialog)
    dialog.show()
    try:
        qtbot.waitUntil(entered.is_set, timeout=5000)
        worker = dialog._verified_worker
        generation = dialog._frame_generation
        thumbnail = BytesIO()
        with Image.new("RGB", (24, 18), "green") as image:
            image.save(thumbnail, format="PNG")
        record.thumbnail_png = thumbnail.getvalue()
        model.upsert(record, thumbnail_only=True)
        assert dialog._verified_worker is worker
        assert dialog._frame_generation == generation
        assert not worker.isInterruptionRequested()
        assert dialog._raw_frame.isNull()
        release.set()
        expected_width = 64 if decode_succeeds else 24
        qtbot.waitUntil(lambda: not dialog.has_pending_workers() and dialog._raw_frame.width() == expected_width,
                       timeout=5000)
        assert len(attempts) == (1 if decode_succeeds else 2)
    finally:
        release.set()
        dialog.reject()
        qtbot.waitUntil(lambda: not dialog.has_pending_workers(), timeout=5000)


def test_prefetch_cancel_on_navigation_and_close_waits_without_blocking(qtbot,tmp_path,monkeypatch):
    rows=records(tmp_path)
    entered,release=Event(),Event()
    launches=[]
    def slow(worker):
        launches.append((worker.generation,tuple(r.asset.asset_id for r in worker.records)))
        entered.set()
        release.wait(8)
    monkeypatch.setattr(detail._PrefetchWorker,"run",slow)
    dialog=detail.PhotoDetailDialog(rows,start_asset_id="0",enable_prefetch=True)
    qtbot.addWidget(dialog)
    dialog.show()
    try:
        qtbot.waitUntil(entered.is_set,timeout=5000)
        first=dialog._prefetch_worker
        assert first.priority()==QThread.Priority.LowPriority
        assert launches[0][1]==("1","2","3")
        dialog.next_photo()
        assert first.isInterruptionRequested()
        assert dialog._prefetch_worker is first and dialog._verified_worker is None
        dialog.reject()
        assert dialog.isVisible() and dialog._close_pending
        ticks=[]
        QTimer.singleShot(0,lambda:ticks.append(True))
        qtbot.waitUntil(lambda:bool(ticks))
        release.set()
        qtbot.waitUntil(lambda:not dialog.isVisible() and not dialog.has_pending_workers(),timeout=10000)
        assert len(launches)==1
    finally:
        release.set()
        dialog.reject()
        qtbot.waitUntil(lambda:not dialog.has_pending_workers(),timeout=10000)


def test_hidden_dismissal_keeps_worker_owned_until_finished(qtbot,tmp_path,monkeypatch):
    rows=records(tmp_path)
    entered,release=Event(),Event()
    def slow(worker):
        entered.set()
        release.wait(8)
    monkeypatch.setattr(detail._PrefetchWorker,"run",slow)
    dialog=detail.PhotoDetailDialog(rows,start_asset_id="0",enable_prefetch=True)
    qtbot.addWidget(dialog)
    dialog.show()
    try:
        qtbot.waitUntil(entered.is_set,timeout=5000)
        worker=dialog._prefetch_worker
        dialog.dismiss_background()
        assert not dialog.isVisible()
        assert dialog.has_pending_workers() and worker.isInterruptionRequested()
        release.set()
        qtbot.waitUntil(lambda:not dialog.has_pending_workers(),timeout=5000)
    finally:
        release.set()
        dialog.reject()
        qtbot.waitUntil(lambda:not dialog.has_pending_workers(),timeout=5000)


def test_shutdown_includes_finished_prefetch_until_gui_delivery(qtbot,tmp_path,monkeypatch):
    from otis_culling.app import MainWindow
    from PySide6.QtGui import QCloseEvent
    rows=records(tmp_path)
    entered,release=Event(),Event()
    def slow(worker):
        entered.set()
        release.wait(8)
    monkeypatch.setattr(detail._PrefetchWorker,"run",slow)
    w=MainWindow(tmp_path/"state",workflow_version=3)
    qtbot.addWidget(w)
    w.show()
    dialog=detail.PhotoDetailDialog(rows,start_asset_id="0",parent=w,enable_prefetch=True)
    qtbot.addWidget(dialog)
    dialog.show()
    try:
        qtbot.waitUntil(entered.is_set,timeout=5000)
        worker=dialog._prefetch_worker
        dialog.dismiss_background()
        release.set()
        assert worker.wait(5000)  # deliberately do not deliver queued finished yet
        assert dialog.has_pending_workers()
        event=QCloseEvent()
        w.closeEvent(event)
        assert not event.isAccepted()
        assert not w._review_history_closed
        qtbot.waitUntil(lambda:w._review_history_closed,timeout=5000)
        assert not dialog.has_pending_workers()
    finally:
        release.set()
        dialog.reject()
        qtbot.waitUntil(lambda:not dialog.has_pending_workers(),timeout=5000)
        w.close()


def test_prefetch_plan_deduplicates_next_three_and_peers(qtbot,tmp_path):
    rows=records(tmp_path,8)
    dialog=detail.PhotoDetailDialog(rows,start_asset_id="0",enable_prefetch=True)
    qtbot.addWidget(dialog)
    try:
        for row,peer in ((rows[1],"4"),(rows[2],"4"),(rows[3],"5")):
            row.quality_evidence["burst_v3"]={"peer_id":peer}
        assert [r.asset.asset_id for r in dialog._prefetch_records()]==["1","2","3","4","5"]
    finally:
        dialog.reject()
        qtbot.waitUntil(lambda:not dialog.has_pending_workers(),timeout=5000)
