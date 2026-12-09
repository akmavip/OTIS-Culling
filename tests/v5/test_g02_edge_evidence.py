from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"unit"))
from v3_records import face, photo, settings
from otis_culling.models.scene_subjects import analyze_scene_subjects
from otis_culling.models.edge_evidence import collect_edge_evidence, confirmed_intruder


def body(region, face_index=None, **extra):
    return dict(region=region,face_index=face_index,pose={},hands={},**extra)


def record(tmp_path, bodies=(), faces=()):
    r=photo(tmp_path,"edge.jpg")
    r.face_evidence["face_observations"]=[face(face_id="main",face_region=[.43,.22,.08,.11]),*faces]
    r.quality_evidence["variant_observation"]={"status":"MEASURED","people":[body([.32,.18,.35,.8],0),*bodies]}
    analyze_scene_subjects([r],settings())
    return r


def edges(r):
    return r.quality_evidence["edge_regions"]


@pytest.mark.parametrize("right,expected",[(.982,"CONFIRMED"),(.979,"SUSPECT"),(.92,"SUSPECT")])
def test_body_contact_threshold_with_separate_role_and_raw_cut(tmp_path,right,expected):
    b=body([right-.10,.32,.10,.62],edge_landmarks=[{"index":14,"point":[1.02,.55],"visibility":.9,"presence":.9}])
    r=record(tmp_path,[b])
    e=next(e for e in edges(r) if e["object_id"]=="body-1")
    assert e["status"]==expected
    assert e["region"]=="body"
    assert e["edge_contact"] is (expected=="CONFIRMED")
    assert confirmed_intruder(r,settings()) is (expected=="CONFIRMED")


def test_near_border_or_missing_face_alone_cannot_confirm(tmp_path):
    r=record(tmp_path,[body([.88,.3,.12,.6])])
    assert edges(r)[0]["status"]=="SUSPECT"
    assert not confirmed_intruder(r,settings())


@pytest.mark.parametrize("x,width,height,expected",[
    (.9463,.0534,.122,"CONFIRMED"),(.94,.0534,.122,"SUSPECT"),(.96,.039,.17,"SUSPECT"),
    (.949,.05,.08,None),
])
def test_face_only_cut_invalid_relative_prominence(tmp_path,x,width,height,expected):
    f=face(face_id="edge",face_region=[x,.3,width,height],validity="UNKNOWN",measurement="DETECTION_ONLY")
    r=record(tmp_path,faces=[f])
    entries=[e for e in edges(r) if e["object_id"]=="edge"]
    if expected is None:
        assert not entries
    else:
        assert entries[0]["status"]==expected
        assert entries[0]["region"]=="face"
        assert confirmed_intruder(r,settings()) is (expected=="CONFIRMED")


def test_invalid_face_and_large_crop_do_not_confirm_without_anchor(tmp_path):
    r=photo(tmp_path,"only.jpg")
    r.face_evidence["face_observations"]=[face(face_id="edge",face_region=[.91,.3,.09,.2],validity="UNKNOWN",measurement="DETECTION_ONLY")]
    r.quality_evidence["variant_observation"]={"status":"MEASURED","people":[]}
    analyze_scene_subjects([r],settings())
    assert not confirmed_intruder(r,settings())


def test_manual_role_protection_all_scope_and_merge(tmp_path):
    b=body([.90,.3,.10,.62],edge_landmarks=[{"index":14,"point":[1.02,.55],"visibility":.9,"presence":.9}])
    r=record(tmp_path,[b])
    assert confirmed_intruder(r,settings())
    r.quality_evidence["subject_policy"]={"roles":{"body-1":"PINNED"}}
    analyze_scene_subjects([r],settings())
    assert not any(e["object_id"]=="body-1" for e in edges(r))
    r.quality_evidence["subject_policy"]={}
    r.quality_evidence["merge_protected"]=True
    analyze_scene_subjects([r],settings())
    assert not confirmed_intruder(r,settings())


def test_hand_not_confirmed_and_stale_fake_status_not_trusted(tmp_path):
    b=body([.75,.4,.15,.4])
    b["hands"]={"right":{"region":[.96,.4,.04,.2]}}
    r=record(tmp_path,[b])
    assert any(e["region"]=="hand" and e["status"]=="SUSPECT" for e in edges(r))
    e=next(e for e in edges(r) if e["region"]=="hand")
    e["status"]="CONFIRMED"
    assert not confirmed_intruder(r,settings())
    r.quality_evidence["edge_regions"]=[{"code":"EDGE_INTRUDER","box":[.9,.2,.1,.8],"status":"CONFIRMED"}]
    assert not confirmed_intruder(r,settings())


def test_area_threshold_and_unmeasured_pose(tmp_path):
    b=body([.96,.3,.04,.62],edge_landmarks=[{"index":14,"point":[1.02,.55],"visibility":.9,"presence":.9}])
    r=record(tmp_path,[b])
    assert edges(r)[0]["area"]==pytest.approx(.0248)
    assert not confirmed_intruder(r,settings())
    r.quality_evidence["variant_observation"]["status"]="UNAVAILABLE"
    analyze_scene_subjects([r],settings())
    assert not any(e["region"]=="body" for e in edges(r))


def test_row_participants_are_protected(tmp_path):
    r=photo(tmp_path,"row.jpg")
    r.face_evidence["face_observations"]=[face(face_id=str(i),face_region=[i*.23,.22,.08,.11]) for i in range(5)]
    r.quality_evidence["variant_observation"]={"status":"MEASURED","people":[]}
    analyze_scene_subjects([r],settings())
    assert not edges(r)


def test_stale_outsider_status_without_actual_group_cannot_confirm(tmp_path):
    b=body([.4,.80,.2,.20],edge_landmarks=[{"index":28,"point":[.51,1.02],"visibility":.9,"presence":.9}])
    r=record(tmp_path,[b])
    r.quality_evidence["outsider_group"]={"status":"CONFIRMED","outsiders":["body-1"]}
    evidence=collect_edge_evidence(r,settings=settings())
    assert not any(e["status"]=="CONFIRMED" for e in evidence)


def test_all_scope_protects_selected_edge_person(tmp_path):
    r=record(tmp_path,[body([.90,.3,.10,.62],edge_landmarks=[{"index":14,"point":[1.02,.55],"visibility":.9,"presence":.9}])])
    analyze_scene_subjects([r],settings(subject_scope="all"))
    assert not confirmed_intruder(r,settings(subject_scope="all"))


def test_pose_retains_real_out_of_frame_landmarks():
    from types import SimpleNamespace
    from otis_culling.models.variant_landmarks import VariantAnalyzer
    points={11:(.85,.40),12:(.95,.40),14:(1.02,.6),16:(1.2,.8)}
    landmarks=[SimpleNamespace(x=points.get(i,(.5,.5))[0],y=points.get(i,(.5,.5))[1],
                visibility=.9 if i in (11,12,14) else 0.,presence=.9 if i in (11,12,14) else 0.) for i in range(33)]
    person=VariantAnalyzer.__new__(VariantAnalyzer)._person(landmarks,1600,1067,[])
    assert person["edge_landmarks"]==[{"index":14,"point":[1.02,.6],"visibility":.9,"presence":.9}]
