"""CM09: stable best-of-group, manual choices and disabled discovery."""
from pathlib import Path

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision, keep_quota
from otis_culling.engine import PhotoAnalysis
from otis_culling.culling.groups import DuplicateService


def _record(n,phash,sharpness,at=100.0):
    name=f"a{n}.jpg"
    asset=PhotoAsset(asset_id=str(n),path=Path(name),root=Path("."),
                     relative_path=name,captured_at=at)
    analysis=PhotoAnalysis(asset,PhotoDecision(str(n)),status="OK")
    analysis.phash=phash
    analysis.color_signature=(20.,30.,40.,3.,3.,3.)
    analysis.sharpness=sharpness
    return analysis


def test_quota_and_deterministic_rank_across_input_order():
    assert keep_quota(7,CullingSettings()) == 3
    data=[_record(i,b"\x00"*32,i) for i in range(7)]
    groups=DuplicateService().build_groups(data,CullingSettings())
    assert len(groups)==1
    assert groups[0].member_ids == tuple(str(i) for i in range(7))
    assert groups[0].machine_selected_ids == ("6","5","4")
    assert DuplicateService().build_groups(list(reversed(data)),CullingSettings())==groups


def test_sensitivity_zero_and_manual_override_wins():
    a,b=_record(1,b"\x00"*32,1),_record(2,b"\x00"*32,2)
    settings=CullingSettings(duplicate_sensitivity=0)
    assert DuplicateService().build_groups([a,b],settings)==()
    settings.duplicate_sensitivity=50
    a.decision.set_manual(True)
    groups=DuplicateService().apply_groups([a,b],settings)
    assert groups
    assert a.decision.is_kept
    assert "DUPLICATE" in a.decision.issues


def test_missing_scores_request_review_without_automatically_rejecting_duplicates():
    records = [
        _record(1, b"\x00" * 32, None),
        _record(2, b"\x00" * 32, float("nan")),
        _record(3, b"\x00" * 32, -1.0),
    ]
    records[1].decision.auto_keep = False
    records[1].decision.issues.add("BLUR")
    records[2].decision.set_manual(False)
    settings = CullingSettings(keep_policy="COUNT", keep_count=1)

    group, = DuplicateService().apply_groups(records, settings)

    assert group.machine_selected_ids == ()
    assert group.ranking_status == "NEEDS_REVIEW"
    assert [record.decision.auto_keep for record in records] == [True, False, True]
    assert [record.decision.override for record in records] == [None, None, False]
    assert all(record.decision.machine_rank is None for record in records)
    assert all("DUPLICATE" in record.decision.issues for record in records)
    assert all("DUPLICATE_GROUP_NEEDS_REVIEW" in record.decision.reason_codes for record in records)


def test_complete_rank_matches_measured_sharpness_and_unscored_members_stay_unranked():
    records = [_record(i, b"\x00" * 32, score)
               for i, score in enumerate((20, 80, 10, 60, None))]
    records[3].decision.set_manual(True)
    settings = CullingSettings(keep_policy="COUNT", keep_count=1)

    group, = DuplicateService().apply_groups(list(reversed(records)), settings)

    assert group.machine_selected_ids == ("1",)
    assert [record.decision.machine_rank for record in records] == [3, 1, 4, 2, None]
    assert [record.decision.auto_keep for record in records] == [False, True, False, False, True]
    assert records[3].decision.is_kept
    assert "DUPLICATE_GROUP_NEEDS_REVIEW" in records[4].decision.reason_codes


def test_subject_focus_beats_sharp_background_and_marks_close_alternative():
    items = [_record(i, bytes(32), frame) for i, frame in enumerate((10000, 50, 12))]
    for rec, score in zip(items, (2, 100, 97)):
        rec.face_evidence = {"face_observations": [
            {"validity": "VALID", "significance": "SUBJECT", "normalized_face_blur": score},
            {"validity": "VALID", "significance": "BACKGROUND", "normalized_face_blur": 900},
        ]}
    items[0].decision.set_manual(True)
    group, = DuplicateService().apply_groups(items, CullingSettings(keep_policy="COUNT", keep_count=1))
    assert group.ranked_member_ids == ("1", "2", "0")
    assert items[2].quality_evidence["group_rank"]["close_alternative"]
    assert items[0].decision.is_kept


def test_hard_rejected_frame_does_not_consume_only_keep_slot():
    hard, viable = _record(1, bytes(32), 100), _record(2, bytes(32), 20)
    hard.decision.auto_keep = False
    hard.decision.issues.add("BLUR")
    group, = DuplicateService().apply_groups([hard, viable], CullingSettings(keep_policy="COUNT", keep_count=1))
    assert group.machine_selected_ids == ("2",)
    assert viable.decision.is_kept and not hard.decision.is_kept
