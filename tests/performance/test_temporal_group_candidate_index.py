"""CM09 performance gate: date-indexed complete-link grouping for distinct bursts."""
from pathlib import Path
from otis_culling.core import CullingSettings,PhotoAsset,PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.culling import groups as module


def _record(index:int, timestamp:float):
    name=f"IMG_{index:05d}.jpg"
    record=PhotoAnalysis(
        asset=PhotoAsset(str(index),Path(name),Path("."),name,captured_at=timestamp),
        decision=PhotoDecision(str(index)),status="OK"
    )
    record.phash=b"\x00"*32
    record.color_signature=(20.,30.,40.,4.,5.,6.)
    record.sharpness=float(index)
    return record


def test_1000_distant_photos_exclude_temporal_candidates_early(monkeypatch):
    photos=[_record(i,100.0+i*90) for i in range(1000)]
    calls=[0]
    original=module.classify_pair
    def counted(*args,**kwargs):
        calls[0]+=1
        return original(*args,**kwargs)
    monkeypatch.setattr(module,"classify_pair",counted)
    assert module.DuplicateService().build_groups(photos,CullingSettings())==()
    assert calls[0]<1000, f"Candidate gating should be bounded: {calls[0]} comparisons"


def test_two_close_photos_are_grouped_without_cross_event_chaining():
    photos=[_record(i,100.0+i*90) for i in range(300)]
    photos[17].asset.captured_at=3000.0
    photos[29].asset.captured_at=3001.0
    first=module.DuplicateService().build_groups(photos,CullingSettings())
    assert len(first)==1
    assert first[0].member_ids==("17","29")
    assert module.DuplicateService().build_groups(list(reversed(photos)),CullingSettings())==first
