"""CM02 source-derived settings, canonical IDs and validators."""
from pathlib import Path
import pytest


def _api():
    assert (Path.cwd() / "src/otis_culling/domain/settings.py").exists(), (
        "CM02 canonical immutable settings validator is not implemented"
    )
    from otis_culling.domain.settings import CullingSettings, SettingsValidationError, validate_settings, serialize_settings
    from otis_culling.domain.ids import compute_asset_id
    return CullingSettings, SettingsValidationError, validate_settings, serialize_settings, compute_asset_id


def test_source_defaults_roundtrip_and_unchanged_legacy_fields():
    Settings, _, validate, serialize, _ = _api()
    s = validate({})
    assert isinstance(s, Settings)
    assert s.schema_version == 2
    assert (s.blur_sensitivity, s.eye_sensitivity, s.duplicate_sensitivity) == (67, 67, 50)
    assert (s.keep_policy, s.keep_percent, s.keep_count) == ("PERCENT", 30, 3)
    assert s.intentional_tilt_deg == 10.0
    assert s.tilt_enabled is False
    assert s.transfer_mode.value == "MOVE"
    assert s.learn_preferences is True
    assert s.output_keep_template == "{tên gốc} da loc"
    assert s.output_reject_template == "{tên gốc} loi"
    assert s.source_file_type_preference == "raw"
    assert validate(serialize(s)) == s


def test_invalid_thresholds_and_unknown_config_do_not_silently_reset():
    _, Error, validate, _, _ = _api()
    for invalid in (
        {"blur_sensitivity": -1},
        {"eye_sensitivity": 101},
        {"keep_policy": "MAGIC"},
        {"keep_percent": 17},
        {"keep_count": 0},
        {"intentional_tilt_deg": -10},
        {"transfer_mode": "ERASE"},
        {"unknown_key": True},
    ):
        with pytest.raises(Error):
            validate(invalid)


def test_valid_count_policy_and_dest_path_serialization(tmp_path):
    _, _, validate, serialize, _ = _api()
    result = validate({
        "keep_policy": "COUNT", "keep_count": 4,
        "destination_root": str(tmp_path / "result"),
    })
    assert result.keep_policy == "COUNT"
    assert result.keep_count == 4
    assert result.destination_root == tmp_path / "result"
    assert serialize(result)["destination_root"] == str(tmp_path / "result")


def test_asset_id_is_source_root_scoped_and_windows_casefold_stable():
    _, _, _, _, identifier = _api()
    first = identifier("wedding1", "raw/DSC001.JPG", "JPG")
    same = identifier("wedding1", "raw/dsc001.jpg", "JPG")
    other_root = identifier("wedding2", "raw/DSC001.JPG", "JPG")
    other_role = identifier("wedding1", "raw/DSC001.JPG", "RAW")
    assert len(first) == 64
    assert first == same
    assert first != other_root
    assert first != other_role
    for rel in ("../secret.jpg", "/outside/secret.jpg", "folder/../../oops.jpg", ""):
        with pytest.raises(ValueError, match="UNSAFE_RELATIVE_PATH"):
            identifier("root", rel, "JPG")
