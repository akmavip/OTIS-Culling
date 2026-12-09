"""CM10: cached metrics reclassification without photo decode or manual loss."""
from pathlib import Path
from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.workflows.reclassify import CachedReclassifier


def _analysis(asset_id,sharpness):
    asset=PhotoAsset(asset_id=asset_id,path=Path(asset_id+".jpg"),
                     root=Path("."),relative_path=asset_id+".jpg",
                     captured_at=100.0)
    record=PhotoAnalysis(asset,PhotoDecision(asset_id),status="OK")
    record.phash=b"\x00"*32
    record.sharpness=sharpness
    record.color_signature=(20.,30.,40.,1.,2.,3.)
    return record


def test_changing_duplicate_sensitivity_reuses_metrics_without_decoding():
    a,b=_analysis("a",2.0),_analysis("b",1.0)
    engine=CachedReclassifier()
    initial=engine.reclassify([a,b],CullingSettings())
    assert sum(not item.decision.is_kept for item in initial)==1
    settings=CullingSettings(duplicate_sensitivity=0)
    updated=engine.reclassify(initial,settings)
    assert all(item.decision.is_kept for item in updated)
    assert all("DUPLICATE" not in item.decision.issues for item in updated)
    assert all(item.phash==b"\x00"*32 for item in updated)


def test_manual_override_survives_cached_reclassification():
    a,b=_analysis("a",2.0),_analysis("b",1.0)
    a.decision.set_manual(False)
    result=CachedReclassifier().reclassify([a,b],CullingSettings(duplicate_sensitivity=0))
    assert result[0].decision.is_kept is False
    assert result[0].decision.override is False
    assert result[1].decision.is_kept is True


def test_frame_warning_preserves_independent_hard_eye_reject():
    a = _analysis("a", 20.0)
    a.face_evidence = {"review_only": False}
    a.decision.issues.add("EYES_CLOSED")
    a.diagnostics.append("FRAME_TILT_REVIEW_ONLY")
    restored, = CachedReclassifier().reclassify([a], CullingSettings())
    assert not restored.decision.is_kept
