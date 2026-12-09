import struct
import numpy as np
import pytest
from otis_culling.sources.raw_header import read_tiff_raw,raw_dimensions,raw_geometry
from otis_culling.media.analysis_frame_v3 import FrameLease
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.performance.perf_planner import plan_analysis,batch_limit,GIB
from otis_culling.performance.perf_profile import read_profile,write_profile
from otis_culling.performance.perf_verify import _equivalent


def _raw(path):
    # Classic TIFF, IFD0 orientation + ExifIFD, two EXIF dimension entries.
    def entry(tag,kind,n,v):
        return struct.pack("<HHII",tag,kind,n,v)
    data=(b"II"+struct.pack("<HI",42,8)+struct.pack("<H",2)
          +entry(274,3,1,6)+entry(34665,4,1,38)+struct.pack("<I",0)
          +struct.pack("<H",2)+entry(40962,4,1,7008)+entry(40963,4,1,4672)
          +struct.pack("<I",0))
    path.write_bytes(data)
    return path


def test_raw_header_bounds_and_orientation(tmp_path):
    p=_raw(tmp_path/"fixture.arw")
    assert raw_geometry(*read_tiff_raw(p))==(7008,4672,6)
    assert raw_dimensions(p)==(7008,4672)
    assert raw_geometry({274:6},{40962:100000,40963:100000}) is None
    p.write_bytes(b"II"+struct.pack("<HI",42,0xffffffff))
    with pytest.raises(ValueError):read_tiff_raw(p)
    assert raw_dimensions(p) is None


def test_raw_lease_once_readonly_and_releases(tmp_path):
    p=_raw(tmp_path/"fixture.arw")
    fp=capture_source_fingerprints((p,))[str(p)]
    pixels=np.zeros((20,30,3),dtype=np.uint8)
    calls=[]
    def decode(path):
        calls.append(path);return pixels.copy()
    lease=FrameLease((p,fp),pixels,decode,raw=True,compatible=True)
    full=lease.get(p)
    assert full is not None and not full.flags.writeable
    assert lease.get(p) is full and calls==[p] and lease.reused==1
    lease.close()
    assert lease.get(p) is None and lease.full is None
    p.write_bytes(p.read_bytes()+b"x")
    assert FrameLease((p,fp),pixels,decode,raw=True,compatible=True).get(p) is None
    assert calls==[p]


def test_admission_respects_memory_and_batch_shape():
    p=plan_analysis(16*GIB,6*GIB,14,int(1.1*GIB))
    assert p.workers==3 and p.workers*p.per_worker_bytes<=p.budget_bytes
    assert plan_analysis(64*GIB,55*GIB,24,2*GIB).workers==16
    assert plan_analysis(16*GIB,GIB,14,GIB).workers==1
    assert batch_limit(12*GIB,100, [1])==1
    assert batch_limit(12*GIB, GIB,[1,2,4,8,16])==4


def test_profile_and_numeric_gate(tmp_path):
    p=tmp_path/"perf-profile.json"
    write_profile(p,"hw1",{"parser":{"decision_verified":False}})
    assert read_profile(p,"hw2") is None
    assert read_profile(p,"hw1")["models"]["parser"]["decision_verified"] is False
    a=np.array([[1.,0.]],np.float32)
    b=np.array([[.9,.1]],np.float32)
    assert _equivalent([a],[b],"dino")[0] is False
    assert _equivalent([a],[a],"parser")[0] is True
