from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.culling.groups import DuplicateService
from otis_culling.culling.scenes import KEY, relation_label, resolve_manual_choices
from otis_culling.culling.variants import compare_variants
from otis_culling.engine import PhotoAnalysis


def frame(key, name, source, score, *, pose=0., measured=True, face_sharpness=.3):
    root=Path('/studio'); path=root/name
    r=PhotoAnalysis(PhotoAsset(key,path,root,name,captured_at=100.),PhotoDecision(key),sharpness=score,
                    phash=bytes(32),color_signature=(10.,20.,30.),eye_status='OPEN',face_count=1)
    r.source_fingerprints[str(path)]={'sha256':sha256(source.encode()).hexdigest()}
    face=dict(face_id='f',face_region=[.42,.2,.12,.15],face_signature=[180,45,91,201,170,20], validity='VALID',
              left_ear=.26,right_ear=.26,ear=.26,smile=.2,squint=.15, yaw=0.,pitch=0.,eye_gaze='CAMERA',
              visibility_measured={s:'CLEAR' for s in ('left_eye','right_eye','nose','mouth')},
              head_direction='FRONT',face_width_px=140, normalized_face_blur=face_sharpness)
    r.face_evidence['face_observations']=[face]
    if measured:
        hands={s:{'shape':[[0.,0.]]*20+[[pose if s=='right' else 0.,.7]]} for s in ('left','right')}
        person={'face_index':0, 'pose':{str(i):[.3,.4] for i in range(11,17)},'hands':hands}
        r.quality_evidence['variant_observation']={'version':1,'status':'MEASURED','people':[person],'size':[600,400],
            'frame':b64encode(bytes(4096)).decode()}
    return r


def test_exactly_one_kept_per_confirmed_set_with_named_peers_and_protection():
    frames = [frame('a','A/DSC.JPG','one',20),frame('b','B/DSC.JPG','one',80),frame('c','C.JPG','one',10),
              frame('d','D.JPG','four',70,pose=.65),frame('e','E.JPG','five',10)]
    frames[-1].quality_evidence['merge_protected']=True
    settings=CullingSettings(workflow_version=3,keep_policy='COUNT',keep_count=9)
    groups=DuplicateService().apply_groups(frames,settings)
    assert len(groups)==1 and groups[0].member_ids==('a','b','c')
    assert [r.decision.is_kept for r in frames]==[False,True,False,True,True]
    assert {r.decision.group_id for r in frames} == {frames[0].decision.group_id}
    rep=next(r for r in frames[:3] if r.decision.is_kept)
    assert 'ảnh được chọn (3 ảnh)' in relation_label(rep) and 'Nhóm ' in relation_label(rep)
    assert rep.asset.relative_path in relation_label(next(r for r in frames[:3] if r is not rep))
    assert frames[3].quality_evidence[KEY]['state']=='VARIANT'
    assert 'ngón tay phải' in frames[3].quality_evidence[KEY]['reason']
    assert frames[4].quality_evidence[KEY]['state']=='PROTECTED' and frames[4].decision.is_kept
    assert DuplicateService().apply_groups(list(reversed(frames)),settings)==groups


def test_complete_link_and_abstention_across_the_fast_scene_gate():
    items=[frame(k,k+'.JPG',k,10,pose=val) for k,val in [('a',0.),('b',.12),('c',.24)]]
    blind=frame('z','z.JPG','z',100,measured=False)
    settings=CullingSettings(workflow_version=3)
    groups=DuplicateService().apply_groups([*items,blind],settings)
    assert [g.member_ids for g in groups]==[('a','b')]
    assert blind.decision.is_kept and items[2].decision.is_kept
    assert blind.quality_evidence[KEY]['state']=='REVIEW'
    assert compare_variants(items[0],items[2]).state=='REVIEW'
    provisional=deepcopy(items)
    DuplicateService().apply_groups(provisional,settings,provisional=True)
    assert all(relation_label(r)=='Tạm gom' and not r.quality_evidence[KEY]['set_id'] for r in provisional)


def test_all_blurry_locked_exceptions_and_disabled_duplicates_protect_donor():
    rows=[frame(k,k+'.JPG','same',val,face_sharpness=.01) for k,val in [('a',100),('b',10),('c',50)]]
    settings=CullingSettings(workflow_version=3)
    for r in rows:
        r.decision.auto_keep=False; r.decision.issues.add('BLUR')
    DuplicateService().apply_groups(rows,settings)
    assert sum(r.decision.is_kept for r in rows)==1 and all('BLUR' in r.decision.issues for r in rows)
    for r in rows: r.decision.set_manual(False)
    resolve_manual_choices(rows)
    assert not any(r.decision.is_kept for r in rows) and all('Bỏ cả bộ' in relation_label(r) for r in rows)
    for r in rows[:2]: r.decision.set_manual(True)
    resolve_manual_choices(rows)
    assert sum(r.decision.is_kept for r in rows)==2 and 'nhiều đại diện' in relation_label(rows[0]).casefold()
    rows[2].decision.override=None; rows[2].quality_evidence['merge_protected']=True
    settings.duplicate_sensitivity=0
    DuplicateService().apply_groups(rows,settings)
    assert rows[2].decision.is_kept and rows[2].quality_evidence[KEY]['state']=='PROTECTED'
