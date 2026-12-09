"""Q36: bounded synthetic JPEG preparation, ordering, and exact pixel reuse."""
from copy import deepcopy
from dataclasses import replace
from threading import Event, enumerate as threads

import numpy as np
import pytest
from PIL import Image

from otis_culling.analysis import load_rgb
from otis_culling.core import disposition
from otis_culling.engine import analyze_asset
from otis_culling.media.analysis_frame_v3 import FrameLease
from otis_culling.models.face_detail import _source
from otis_culling.models.variant_landmarks import _source_rgb
from otis_culling.sources.fingerprints import capture_source_fingerprints, FingerprintCancelled
from otis_culling.workflows.adaptive_prefetch import (
    GIB,MIB,HardwareBudget,RunStrategy,OrderedPrefetch,choose_worker_plan,
    jpeg_dimensions,prepare_input,ordered_prepared,
)
from test_v9_shoot_r3 import settings3,fixtures
from test_v9_shoot_r21 import Identity
from v3_records import photo


def test_bounded_prefetch_decode_and_order_equivalence(tmp_path,monkeypatch):
    hw=HardwareBudget(16*GIB,8*GIB,16,32)
    plan=choose_worker_plan(hw,1800,1000)
    assert plan.workers==8 and plan.bytes_budget==4*GIB
    assert plan.reservation_per_item==128*MIB+12*1800*1000
    assert choose_worker_plan(None,1800,1000).workers==1
    assert choose_worker_plan(hw,0,1000).bytes_budget==0
    assert choose_worker_plan(HardwareBudget(8*GIB,GIB,8,16),1800,1000).workers==1

    rows=[photo(tmp_path,f"jpeg-{i}.jpg") for i in range(2)]
    pixels=np.random.default_rng(42).integers(0,256,(1000,1800,3),dtype=np.uint8)
    for r in rows:
        Image.fromarray(pixels).save(r.asset.path,quality=90)
    assets=[r.asset for r in rows]
    assert jpeg_dimensions(assets[0])==(1800,1000)
    actual=prepare_input(assets[0],(1800,1000),plan.reservation_per_item,lambda:False)
    assert actual is not None and not actual.preview_RGB.flags.writeable
    assert np.array_equal(actual.preview_RGB,load_rgb(assets[0].path))

    second_ready=Event()
    finished=[]
    def loader(asset,dimensions,reservation,cancel):
        if asset.asset_id==assets[0].asset_id:
            assert second_ready.wait(3)
        finished.append(asset.asset_id)
        if asset.asset_id==assets[1].asset_id:
            second_ready.set()
        return asset.asset_id
    pool=OrderedPrefetch(replace(plan,workers=2),loader=loader,resources=lambda:hw)
    try:
        assert pool.submit(0,assets[0],(1800,1000))
        assert pool.submit(1,assets[1],(1800,1000))
        assert pool.take(0)==assets[0].asset_id
        assert finished==[assets[1].asset_id,assets[0].asset_id]
        assert pool.reserved==2*plan.reservation_per_item
        pool.release(0)
        assert pool.take(1)==assets[1].asset_id
        pool.release(1)
        assert pool.reserved==0 and pool.peak_reserved<=plan.bytes_budget
    finally:
        second_ready.set()
        pool.close()
    assert not pool.pending
    assert not any(t.name.startswith("OTIS-prep") for t in threads())
    tight=OrderedPrefetch(replace(plan,bytes_budget=plan.reservation_per_item),resources=lambda:hw)
    try:
        assert tight.submit(0,assets[0],(1800,1000))
        assert not tight.submit(1,assets[1],(1800,1000))
        tight.stop.set()
        with pytest.raises(FingerprintCancelled):
            tight.take(0)
    finally:
        tight.close()
    assert tight.reserved==0 and not tight.pending
    assert not any(t.name.startswith("OTIS-prep") for t in threads())
    prepared=list(ordered_prepared(assets,lambda a:True,lambda:False,
                                  strategy=RunStrategy(True),resources=lambda:hw))
    assert [a.asset_id for a,_ in prepared]==[a.asset_id for a in assets]
    assert all(p is not None for _,p in prepared)
    assert all(p is None for _,p in ordered_prepared(assets,lambda a:True,lambda:False,
                                      strategy=RunStrategy(True),resources=lambda:None))

    calls=[]
    def full_loader(path,**kw):
        calls.append(path)
        return load_rgb(path,**kw)
    a=assets[0]
    preview=actual.preview_RGB
    fp=capture_source_fingerprints((a.path,))[str(a.path)]
    lease=FrameLease((a.path,fp),preview,full_loader)
    try:
        face,handled=lease.face_source(a.path,preview)
        assert handled and np.array_equal(np.asarray(face),np.asarray(_source(a.path,preview)))
        assert np.array_equal(_source_rgb(rows[0],preview,lease),_source_rgb(rows[0],preview))
        assert len(calls)==1 and lease.reused==1
        assert lease.get(tmp_path/"incompatible.raw") is None
    finally:
        lease.close()
    assert lease.full is None and lease.closed

    # Native pose/face boundary only: all engine quality and policy work is real.
    def measured(record,rgb,**kwargs):
        record.quality_evidence["variant_observation"]={"version":1,"status":"MEASURED",
          "size":[rgb.shape[1],rgb.shape[0]],"people":[]}
    monkeypatch.setattr("otis_culling.models.variant_landmarks.measure_variants",measured)
    serial=analyze_asset(a,settings3(),force_cold=True)
    parallel=analyze_asset(a,settings3(),force_cold=True,prepared=actual,strategy=RunStrategy(True))
    assert serial.status==parallel.status=="OK"
    assert (serial.phash,serial.sharpness,serial.thumbnail_png,serial.source_fingerprints)==(
        parallel.phash,parallel.sharpness,parallel.thumbnail_png,parallel.source_fingerprints)
    assert serial.quality_evidence==parallel.quality_evidence
    assert disposition(serial)==disposition(parallel)
    Image.fromarray(255-pixels).save(a.path,quality=90)
    changed=analyze_asset(a,settings3(),force_cold=True,prepared=actual,strategy=RunStrategy(True))
    assert changed.status=="OK" and changed.thumbnail_png!=serial.thumbnail_png
    stale=FrameLease((a.path,fp),preview,full_loader)
    try:
        assert stale.get(a.path) is None
    finally:
        stale.close()

    from otis_culling.culling.shoot_selector_v3 import apply_shoot_selector_v3
    source=fixtures(tmp_path,2)
    serial_rows=deepcopy(source)
    parallel_rows=deepcopy(source)
    monkeypatch.setattr("otis_culling.workflows.adaptive_prefetch.hardware_budget",lambda:hw)
    apply_shoot_selector_v3(serial_rows,settings3(),Identity())
    apply_shoot_selector_v3(parallel_rows,settings3(),Identity(),strategy=RunStrategy(True))
    assert [disposition(r) for r in serial_rows]==[disposition(r) for r in parallel_rows]
    assert [r.quality_evidence.get("delivery_v9") for r in serial_rows]==[
        r.quality_evidence.get("delivery_v9") for r in parallel_rows]
    # Exercise the actual scan/score/final-manifest pipeline and a real isolated
    # SQLite connection. Only native pose measurement is stubbed above.
    from otis_culling.workflows.stream_analysis import analyze_stream,source_roots
    from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore
    from otis_culling.workflows import adaptive_prefetch
    from otis_culling.otis_profiles import snapshot_settings
    from otis_culling.core import CullingSettings
    folder=tmp_path/"stream-input"
    folder.mkdir()
    for i in range(3):
        Image.fromarray(pixels[:100,:180]).save(folder/f"stream-{i}.jpg")
    policy=deepcopy(settings3().decision_policy)
    policy["params"]["duplicate_sensitivity"]=0
    settings=snapshot_settings(CullingSettings(workflow_version=3),policy)
    real_ordered=adaptive_prefetch.ordered_prepared
    monkeypatch.setattr(adaptive_prefetch,"ordered_prepared",
        lambda assets,eligible,cancel,**kwargs:real_ordered(assets,eligible,cancel,resources=lambda:hw,**kwargs))
    results=[]
    for auto in (False,True):
        store=AnalysisCheckpointStore(tmp_path/f"stream-{auto}.db",folder,None,settings,"fixture")
        try:
            published=[]
            rows=analyze_stream(source_roots(folder,None,"JPG_PLUS_RAW"),settings,
                checkpoint_store=store,force_cold=True,strategy=RunStrategy(auto),
                on_photo=lambda record,i,n:published.append(record.asset.asset_id))
            assert len(rows)==3 and len(set(published))==3
            assert store.connection.execute("select count(*) from analysis_checkpoints").fetchone()[0]==3
            def semantic(row):
                quality=deepcopy(row.quality_evidence)
                # Elapsed wall time is intentionally different between strategies.
                # Preserve all membership, counts, decisions, reasons and proof fields.
                quality.get("delivery_summary_v9",{}).pop("elapsed_ms",None)
                return (row.asset.asset_id,row.source_fingerprints,row.phash,quality,disposition(row))
            results.append([semantic(r) for r in rows])
        finally:
            store.close()
    for left,right in zip(*results):
        if left!=right:
            fields=[k for k in set(left[3])|set(right[3]) if left[3].get(k)!=right[3].get(k)]
            assert left==right,("semantic difference",left[0],fields,
                [(k,left[3].get(k),right[3].get(k)) for k in fields])
    assert results[0]==results[1]
