from copy import deepcopy

import pytest

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision, disposition
from otis_culling.culling.decision_policy import evaluate
from otis_culling.domain.settings import validate_settings
from otis_culling.engine import PhotoAnalysis
from otis_culling.otis_profiles import factory_snapshot, snapshot_settings


def candidate(tmp_path, primary=False):
    row = PhotoAnalysis(PhotoAsset('a', tmp_path/'a.jpg', tmp_path, 'a.jpg', 'JPG'), PhotoDecision('a'), workflow_version=3)
    row.status = 'OK'
    row.eye_status = 'UNKNOWN'
    row.decision.auto_keep = primary
    row.quality_evidence['burst_v3'] = dict(state='MOMENT', representative_id='a' if primary else 'other',
                                          representative_name='a.jpg' if primary else 'other.jpg')
    return row


@pytest.mark.parametrize('secondary', ['keep', 'review', 'reject'])
def test_editorial_secondary_obeys_profile_and_transfer_outcome(tmp_path, secondary):
    policy = factory_snapshot('automatic')
    assert policy['params']['moment_style'] == 'balanced'
    policy['rules']['SAME_MOMENT']['action'] = secondary
    for primary in (True,False):
        r = candidate(tmp_path, primary)
        evaluate(r, snapshot_settings(CullingSettings(workflow_version=3), policy))
        assert disposition(r) == ('keep' if primary else secondary)
        assert r.quality_evidence['policy_result']['final_reason'] == ('REPRESENTATIVE_MOMENT' if primary else 'SAME_MOMENT')


def test_editorial_all_unusable_does_not_create_an_artificial_keeper(tmp_path):
    r = candidate(tmp_path)
    r.quality_evidence['burst_v3'].update(exception='NO_USABLE_REP', representative_id=None, representative_name='')
    r.quality_evidence['policy_result'] = dict(action='reject',winning='BLUR',moment_action='keep')
    assert disposition(r)=='reject'
    r.decision.set_manual(True)
    assert disposition(r)=='keep'


def test_old_profile_can_be_compared_with_new_without_silently_applying_editorial_choices():
    from otis_culling.desktop.profile_editor import describe_diff
    old=factory_snapshot('automatic')
    old['rules'].pop('SAME_MOMENT', None)
    old['params'].pop('moment_style',None)
    new=factory_snapshot('automatic')
    assert any('khoảnh khắc' in line.lower() for line in describe_diff(old,new))
    changed=deepcopy(new)
    changed['params']['moment_style']='bad input'
    with pytest.raises(ValueError):
        validate_settings({'decision_policy': changed})


@pytest.mark.parametrize('previous,new,rule,enabled,expected', [
    ('CONFIRMED','MOMENT','SAME_MOMENT',True,'reject'),
    ('CONFIRMED','MOMENT','SAME_MOMENT',False,'keep'),
    ('MOMENT','CONFIRMED','CONFIRMED_DUPLICATE',True,'review'),
    ('MOMENT','CONFIRMED','CONFIRMED_DUPLICATE',False,'keep'),
])
def test_reassignment_in_mixed_set_retains_profile_choices(tmp_path, previous, new, rule, enabled, expected):
    row = candidate(tmp_path)
    relation = row.quality_evidence['burst_v3']
    relation['state'] = previous
    policy = factory_snapshot('automatic')
    policy['rules'][rule].update(enabled=enabled, action='reject' if new == 'MOMENT' else 'review')
    evaluate(row, snapshot_settings(CullingSettings(workflow_version=3), policy))
    relation['state'] = new
    assert disposition(row) == expected
