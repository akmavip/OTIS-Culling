"""G7: history metadata is read-only, viewport-first and generation guarded."""
from threading import Event
from time import perf_counter
from PIL import Image
from PySide6.QtCore import QTimer
from otis_culling.app import MainWindow
from otis_culling.core import PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.storage.session_catalog import SessionCatalog
from otis_culling.sources.fingerprints import capture_source_fingerprints


def saved(w,root,count=1):
    root.mkdir()
    rows=[]
    for i in range(count):
        path=root/f"{i:04}.jpg"
        Image.new("RGB",(64,48),(i%255,80,120)).save(path)
        row=PhotoAnalysis(PhotoAsset(root.name+str(i),path,root,path.name),
                          PhotoDecision(root.name+str(i),override=True),status="OK")
        row.source_fingerprints=capture_source_fingerprints((path,))
        rows.append(row)
    return w.session_catalog.record_run(root,None,source_mode="JPG_PLUS_RAW",records=rows,settings=w.settings)


def test_readonly_snapshot_preserves_settings_decisions_and_db(qtbot,tmp_path):
    w=MainWindow(tmp_path/"state",workflow_version=3)
    qtbot.addWidget(w)
    entry=saved(w,tmp_path/"album",4)
    try:
        db=w.session_catalog.connection
        original=db.total_changes
        read,rows,settings=SessionCatalog.load_run_snapshot_readonly(w.session_catalog.db_path,entry.run_id)
        assert read==entry and len(rows)==4
        assert all(r.decision.override is True and not r.thumbnail_png for r in rows)
        assert settings==w.settings
        assert db.total_changes==original
    finally:
        w.close()


def test_slow_history_load_keeps_gui_responsive_and_latest_generation_wins(qtbot,tmp_path,monkeypatch):
    w=MainWindow(tmp_path/"state",workflow_version=3)
    qtbot.addWidget(w); w.show()
    first=saved(w,tmp_path/"first")
    second=saved(w,tmp_path/"second")
    entered,release=Event(),Event()
    original=SessionCatalog.load_run_snapshot_readonly
    def blocked(path,run_id,**kw):
        if run_id==first.run_id:
            entered.set()
            release.wait(8)
        return original(path,run_id,**kw)
    monkeypatch.setattr(SessionCatalog,"load_run_snapshot_readonly",staticmethod(blocked))
    ready=[]
    w.history_ready.connect(lambda run,g:ready.append(run))
    try:
        w.reopen_history_entry(first)
        qtbot.waitUntil(entered.is_set,timeout=5000)
        assert w._history_loading and not w.grid.isEnabled()
        ticks=[]
        QTimer.singleShot(0,lambda:ticks.append(True))
        qtbot.waitUntil(lambda:bool(ticks))
        w.reopen_history_entry(second)
        release.set()
        qtbot.waitUntil(lambda:ready==[second.run_id],timeout=15000)
        assert w._active_catalog_run_id==second.run_id
        assert [r.asset.asset_id for r in w.model.analyses]==["second0"]
        assert w.grid.isEnabled() and not w._history_loading
        assert w._analysis_worker is None
    finally:
        release.set()
        w.close()
        qtbot.waitUntil(lambda:w._review_history_closed,timeout=10000)


def test_initial_viewport_only_and_later_scroll_hydrates(qtbot,tmp_path):
    w=MainWindow(tmp_path/"state",workflow_version=3)
    qtbot.addWidget(w); w.resize(900,650); w.show()
    entry=saved(w,tmp_path/"album",80)
    ready=[]
    w.history_ready.connect(lambda run,g:ready.append((run,g)))
    try:
        begin=perf_counter()
        w.reopen_history_entry(entry)
        qtbot.waitUntil(lambda:bool(ready),timeout=15000)
        elapsed=1000*(perf_counter()-begin)
        print(f"G07_HISTORY_SYNTHETIC_80_FIRST_PAINT_MS={elapsed:.2f}")
        assert ready[0][0]==entry.run_id
        assert w.model.rowCount()==80 and w.model.filter_index.counts["KEEP"]["ANY"]==80
        first=[r for r in w.model.analyses if r.thumbnail_png]
        assert 0<len(first)<80
        last=w.model.get(w.model.index(w.model.rowCount()-1,0))
        assert not last.thumbnail_png
        w.grid.scrollToBottom()
        qtbot.waitUntil(lambda:bool(last.thumbnail_png),timeout=10000)
        assert all(r.decision.override is True for r in w.model.analyses)
        assert len(w.session_catalog.list_runs())==1
    finally:
        w.close()
        qtbot.waitUntil(lambda:w._review_history_closed,timeout=10000)


def test_synthetic_source_analysis_after_history_changes(qtbot,tmp_path,monkeypatch):
    """Expose terminal error rather than masking it as an analysis timeout."""
    from otis_culling.models import isolated_face
    class NoFaces:
        def __init__(self,*args,**kwargs): pass
        def analyze(self,rgb):
            return {"eye_status":"NO_FACE","face_count":0,"issues":[]}
        def close(self): pass
    monkeypatch.setattr(isolated_face,"IsolatedFaceAnalyzer",NoFaces)
    w=MainWindow(tmp_path/"state",workflow_version=3)
    qtbot.addWidget(w)
    w.show()
    entry=saved(w,tmp_path/"album")
    try:
        w.set_source_folder(entry.source_root)
        w.start_analysis()
        qtbot.waitUntil(lambda:w.analysis_finished or w.last_error is not None,timeout=20000)
        assert w.last_error is None, w.last_error
        assert w.analysis_finished
    finally:
        w.close()
        qtbot.waitUntil(lambda:w._review_history_closed,timeout=10000)


def test_cached_asset_final_manifest_reuses_raw_subject_pixels(tmp_path):
    from copy import deepcopy
    from otis_culling.core import CullingSettings
    from otis_culling.engine import analyze_asset
    path=tmp_path/"one.jpg"
    Image.new("RGB",(128,96),(110,80,70)).save(path)
    asset=PhotoAsset("one",path,tmp_path,path.name)
    settings=CullingSettings(workflow_version=3)
    first=analyze_asset(asset,settings)
    assert first.status=="OK"
    raw=deepcopy(first.quality_evidence["subject_quality_raw_v5"])
    final=analyze_asset(asset,settings,prior=first)
    assert final.status=="OK"
    assert final.quality_evidence["subject_quality_raw_v5"]==raw
    assert final.source_fingerprints==first.source_fingerprints


def test_unreadable_v5_source_never_raises_unbound_pixels(tmp_path):
    from otis_culling.core import CullingSettings
    from otis_culling.engine import analyze_asset
    asset=PhotoAsset("missing",tmp_path/"missing.jpg",tmp_path,"missing.jpg")
    result=analyze_asset(asset,CullingSettings(workflow_version=3))
    assert result.status=="UNREADABLE"
    assert "UNREADABLE" in result.decision.issues


def test_history_ready_requires_paint_with_pixels_not_only_queued_placeholder(qtbot,tmp_path,monkeypatch):
    w=MainWindow(tmp_path/"state",workflow_version=3)
    qtbot.addWidget(w)
    entry=saved(w,tmp_path/"album")
    _,rows,_=SessionCatalog.load_run_snapshot_readonly(w.session_catalog.db_path,entry.run_id)
    row=rows[0]
    # Simulate the queued notification from a paint that occurred before
    # the verified thumbnail was delivered, even though the model now has it.
    from io import BytesIO
    image=BytesIO()
    Image.new("RGB",(64,48)).save(image,format="PNG")
    row.thumbnail_png=image.getvalue()
    w.model.replace(list(rows))
    w._active_catalog_run_id=entry.run_id
    w._history_active=True
    w._history_loading=True
    key=row.asset.asset_id
    monkeypatch.setattr(w.grid,"history_visible_ids",lambda:(key,))
    ready=[]
    w.history_ready.connect(lambda *args:ready.append(args))
    try:
        w._history_viewport_painted(w._history_generation,((key,False),))
        assert not ready and w._history_loading
        w._history_viewport_painted(w._history_generation,((key,True),))
        assert len(ready)==1 and not w._history_loading
    finally:
        w.close()
