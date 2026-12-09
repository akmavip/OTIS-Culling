"""V10 capability and metadata contract; no owner RAW or native models."""
from dataclasses import replace
from pathlib import Path
from datetime import datetime, timezone
import numpy as np
import pytest
from PIL import Image
from otis_culling.analysis import load_rgb
from otis_culling.core import disposition
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.media.analysis_frame_v3 import FrameLease
from otis_culling.workflows.adaptive_prefetch import HardwareBudget,GIB,choose_worker_plan,RunStrategy,ordered_prepared,prepare_input
from otis_culling.models.face_detail import _source
from v3_records import photo


def test_capability_metadata_frame_reuse_and_worker_equivalence(tmp_path,monkeypatch):
    from otis_culling.workflows.adaptive_prefetch import media_dimensions
    from otis_culling.engine import analyze_asset,_refresh_source_metadata
    from otis_culling.sources.exif import ExifObservation
    from test_v10_lean_culling import settings4
    pixels=np.random.default_rng(62).integers(0,256,(900,1800,3),dtype=np.uint8)
    images=[]
    for i,(fmt,suffix) in enumerate((("JPEG","jpg"),("MPO","jpg"),("PNG","png"))):
        item=photo(tmp_path,f"fixture-{i}.{suffix}")
        exif=Image.Exif()
        exif[274]=6
        if fmt=="MPO":
            Image.fromarray(pixels).save(item.asset.path,format="MPO",save_all=True,
                                          append_images=[Image.fromarray(255-pixels)],exif=exif)
        else:
            Image.fromarray(pixels).save(item.asset.path,format=fmt,exif=exif)
        images.append(item.asset)
    hw=HardwareBudget(16*GIB,8*GIB,16,32)
    plan=choose_worker_plan(hw,1800,900)
    for a in images:
        assert media_dimensions(a)==(1800,900)
        prep=prepare_input(a,(1800,900),plan.reservation_per_item,lambda:False,compatible=True)
        preview=load_rgb(a.path)
        assert prep is not None and np.array_equal(prep.preview_RGB,preview)
        fp=capture_source_fingerprints((a.path,))[str(a.path)]
        lease=FrameLease((a.path,fp),preview,load_rgb,compatible=True)
        try:
            full,handled=lease.face_source(a.path,preview)
            assert handled and np.array_equal(np.asarray(full),np.asarray(_source(a.path,preview)))
            assert np.array_equal(lease.get(a.path),load_rgb(a.path,max_side=0))
            assert lease.reused==1
        finally:
            lease.close()
    bad=photo(tmp_path,"bad.png").asset
    assert media_dimensions(bad) is None
    multi=photo(tmp_path,"multi.tiff").asset
    Image.fromarray(pixels).save(multi.path,save_all=True,append_images=[Image.fromarray(pixels)])
    assert media_dimensions(multi) is None
    prepared=list(ordered_prepared(images,lambda a:True,lambda:False,
                                  strategy=RunStrategy(True,True),resources=lambda:hw))
    assert all(p is not None for _,p in prepared)
    assert [a.asset_id for a,_ in prepared]==[a.asset_id for a in images]
    # Native boundary stub; real quality/metadata/decision pipeline.
    def measured(record,rgb,**kw):
        record.quality_evidence["variant_observation"]={"version":1,"status":"MEASURED","size":[rgb.shape[1],rgb.shape[0]],"people":[]}
    monkeypatch.setattr("otis_culling.models.variant_landmarks.measure_variants",measured)
    a,prep=prepared[1]
    s=analyze_asset(a,settings4(),force_cold=True)
    q=analyze_asset(a,settings4(),force_cold=True,prepared=prep,strategy=RunStrategy(True,True))
    assert s.status==q.status=="OK"
    assert (s.phash,s.sharpness,s.thumbnail_png,s.source_fingerprints)==(q.phash,q.sharpness,q.thumbnail_png,q.source_fingerprints)
    assert s.quality_evidence==q.quality_evidence and disposition(s)==disposition(q)
    raw=photo(tmp_path,"raw.arw").asset
    raw.media_type="RAW"
    fp=capture_source_fingerprints((raw.path,))
    clock={"version":1,"stream":"a"*64,"kind":"UTC","seconds":1800000000.125,"sequence":None,"confidence":"MODEL_FOLDER"}
    header=ExifObservation(100,100,1,datetime.fromtimestamp(clock["seconds"],timezone.utc),"EXIF",clock)
    monkeypatch.setattr("otis_culling.sources.exif.inspect_raw_capture",lambda *args:header)
    assert _refresh_source_metadata(raw,fp,(100,100),3,selector_version=4).capture_clock==clock
    assert _refresh_source_metadata(raw,fp,(100,100),3,selector_version=3).capture_clock is None
    monkeypatch.setattr("otis_culling.sources.exif.inspect_raw_capture",lambda *args:None)
    assert _refresh_source_metadata(raw,fp,(100,100),3,selector_version=4).capture_clock is None
