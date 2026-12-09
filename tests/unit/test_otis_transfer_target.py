import pytest

from otis_culling.app import SessionStore
from otis_culling.domain.settings import SettingsValidationError, validate_settings


def test_older_settings_keep_the_original_target(tmp_path):
    store = SessionStore(tmp_path)
    store.settings_path.write_text('{"keep_count": 4}', encoding="utf-8")
    loaded = store.load_settings()
    assert (loaded.keep_count, loaded.transfer_target) == (4, "KEEP")
    loaded.transfer_target = "REJECT"
    assert store.save_settings(loaded)
    assert SessionStore(tmp_path).load_settings().transfer_target == "REJECT"


def test_unknown_target_is_rejected():
    with pytest.raises(SettingsValidationError, match="INVALID_SETTING:transfer_target"):
        validate_settings({"transfer_target": "ALL"})
