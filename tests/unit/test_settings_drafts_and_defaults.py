"""CM10: source defaults, copy-on-write drafts and validation."""
import pytest
from otis_culling.domain.settings import CullingSettings, SettingsValidationError
from otis_culling.workflows.settings_controller import SettingsController


def test_cancel_discards_draft_and_reset_is_draft_only():
    ctrl=SettingsController(CullingSettings())
    assert ctrl.active.blur_sensitivity==67
    ctrl.open_draft()
    ctrl.set_draft("blur_sensitivity",85)
    assert ctrl.active.blur_sensitivity==67
    assert ctrl.draft.blur_sensitivity==85
    ctrl.reset_draft()
    assert ctrl.draft.blur_sensitivity==67
    ctrl.set_draft("duplicate_sensitivity",0)
    ctrl.discard()
    assert ctrl.active.duplicate_sensitivity==50
    assert ctrl.draft is None


def test_commit_validated_configuration():
    ctrl=SettingsController(CullingSettings())
    ctrl.open_draft()
    ctrl.set_draft("keep_policy","COUNT")
    ctrl.set_draft("keep_count",4)
    committed=ctrl.commit()
    assert (committed.keep_policy,committed.keep_count)==("COUNT",4)
    assert ctrl.active==committed
    assert ctrl.draft is None
    assert committed.transfer_mode.value=="MOVE"


def test_invalid_settings_cannot_change_active():
    ctrl=SettingsController(CullingSettings())
    ctrl.open_draft()
    with pytest.raises(SettingsValidationError):
        ctrl.set_draft("eye_sensitivity",200)
    assert ctrl.active.eye_sensitivity==67
    assert ctrl.draft.eye_sensitivity==67
