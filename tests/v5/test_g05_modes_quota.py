"""G5: new policy schema must not silently upgrade existing profiles."""
import json
import sqlite3

import pytest

from otis_culling.core import CullingSettings
from otis_culling.otis_profiles import ProfileStore, factory_snapshot, snapshot_settings
from otis_culling.culling.review_quota import quota_strategy
from otis_culling.domain.settings import validate_settings, SettingsValidationError


def opts(mode, **kw):
    return snapshot_settings(CullingSettings(workflow_version=3), factory_snapshot(mode, **kw))


def test_new_factory_modes_and_legacy():
    assert quota_strategy(opts("standard")) == "hard"
    assert quota_strategy(opts("automatic")) == "soft"
    assert quota_strategy(opts("less_review")) == "soft"
    assert quota_strategy(opts("cautious")) == "none"
    old = opts("cautious", policy_version=0)
    assert quota_strategy(old) == "soft"
    assert "EVIDENCE_UNKNOWN" not in old.decision_policy["rules"]
    assert opts("standard").decision_policy["params"]["review_quota_percent"] == 10
    assert opts("standard").decision_policy["rules"]["EDGE_INTRUDER"]["action"] == "reject"
    assert opts("automatic").decision_policy["rules"]["EDGE_INTRUDER"]["action"] == "reject"
    assert opts("less_review").decision_policy["rules"]["EDGE_INTRUDER"]["action"] == "keep"
    assert opts("cautious").decision_policy["rules"]["EDGE_INTRUDER"]["action"] == "review"


def test_migration_preserves_old_defaults_and_explicit_overrides():
    db = sqlite3.connect(":memory:")
    store = ProfileStore(db, CullingSettings())
    old = {"params":{"review_quota_percent":12},"rules":{"BLUR":{"action":"keep"}}}
    db.execute("INSERT INTO decision_profiles VALUES('legacy','Old',5,?)",(json.dumps(old),))
    snap = store.snapshot("legacy","automatic")
    assert snap["version"] == 5
    assert snap["params"]["review_quota_percent"] == 12
    assert snap["rules"]["BLUR"]["action"] == "keep"
    assert snap["rules"]["EDGE_INTRUDER"]["action"] == "keep"
    assert quota_strategy(snapshot_settings(CullingSettings(workflow_version=3),snap)) == "soft"
    store.save(snap,"Old")
    assert store.snapshot("legacy","automatic")["rules"]["EDGE_INTRUDER"]["action"] == "keep"
    new = store.save(factory_snapshot("cautious"),"New",copy=True)
    assert quota_strategy(snapshot_settings(CullingSettings(workflow_version=3),store.snapshot(new,"cautious"))) == "none"


@pytest.mark.parametrize("bad",[0,.009,1.01,float("nan"),float("inf"),True,".03"])
def test_edge_area_validation(bad):
    snap = factory_snapshot("automatic")
    snap["params"]["edge_reject_min_area"] = bad
    with pytest.raises(SettingsValidationError):
        validate_settings({"decision_policy":snap})


@pytest.mark.parametrize("value",[.01,.03,1.0])
def test_edge_area_valid(value):
    snap = factory_snapshot("standard")
    snap["params"]["edge_reject_min_area"] = value
    assert validate_settings({"decision_policy":snap}).decision_policy["params"]["edge_reject_min_area"] == value


def _rows(tmp_path, count, *, weak=False):
    from pathlib import Path
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"unit"))
    from v3_records import photo,face
    rows=[]
    for i in range(count):
        r=photo(tmp_path,f"{i:04}.jpg",issues=["SIMILAR_REVIEW"] if weak else [])
        r.face_evidence["face_observations"]=[face(head_direction="SIDE" if weak else "FRONT")]
        r.quality_evidence["subject_context"]={"face_ids":["face-0"]}
        if weak:
            r.quality_evidence["burst_v3"]={"state":"REVIEW","review_conflict":"uncertain"}
        rows.append(r)
    return rows


@pytest.mark.parametrize("count,limit",[(844,84),(10,1)])
def test_standard_hard_cap_existing_rule_reviews(tmp_path,count,limit):
    from otis_culling.culling.review_quota import apply_review_quota
    from otis_culling.core import disposition
    from otis_culling.culling.decision_policy import evaluate
    cfg=opts("standard")
    rows=_rows(tmp_path,count,weak=True)
    for r in rows:
        evaluate(r,cfg)
    report=apply_review_quota(rows,cfg)
    assert sum(disposition(r)=="review" for r in rows)==limit
    assert report["limit"]==limit and report["valid_count"]==count
    assert report["review_count"]==limit and not report["conflict"]
    outside=[r for r in rows if disposition(r)=="keep"]
    assert len(outside)==count-limit
    assert all("SUSPECT_OUTSIDE_QUOTA" in r.quality_evidence["policy_result"]["positive_signs"] for r in outside)
    assert all(r.quality_evidence["review_quota"]["original_reasons"] for r in outside)
    initial=[disposition(r) for r in rows]
    assert apply_review_quota(rows,cfg)==report
    assert [disposition(r) for r in rows]==initial


def test_protected_review_conflict_and_manual_preserved(tmp_path):
    from otis_culling.culling.review_quota import apply_review_quota
    from otis_culling.core import disposition
    from otis_culling.culling.decision_policy import evaluate
    cfg=opts("standard")
    rows=_rows(tmp_path,10,weak=True)
    for r in rows[:2]:
        r.quality_evidence["merge_protected"]=True
    rows[2].decision.override=True
    for r in rows:
        evaluate(r,cfg)
    report=apply_review_quota(rows,cfg)
    assert report["conflict"] and report["protected_review"]==2
    assert report["review_count"]==2
    assert [disposition(r) for r in rows[:3]]==["review","review","keep"]


def test_cautious_is_not_capped(tmp_path):
    from otis_culling.culling.review_quota import apply_review_quota
    from otis_culling.core import disposition
    from otis_culling.culling.decision_policy import evaluate
    rows=_rows(tmp_path,10,weak=True)
    cfg=opts("cautious")
    for r in rows:
        evaluate(r,cfg)
    apply_review_quota(rows,cfg)
    assert all(disposition(r)=="review" for r in rows)
