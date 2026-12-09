"""V6 profile values reach the same consumers used by analysis and replay."""
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
import sqlite3

import pytest

from otis_culling.core import CullingSettings, disposition
from otis_culling.culling.decision_policy import evaluate
from otis_culling.domain.settings import SettingsValidationError, validate_settings
from otis_culling.otis_profiles import ProfileStore, factory_snapshot, snapshot_settings
from v3_records import face, photo


@pytest.fixture
def stored_profiles():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
        yield ProfileStore(connection, CullingSettings())


def effective(store, mode="automatic", *, params=None, rules=None):
    draft = factory_snapshot(mode)
    draft["params"].update(params or {})
    for code, values in (rules or {}).items():
        draft["rules"][code].update(values)
    identifier = store.save(draft, f"Gu thử {len(store.choices())}")
    store.set_default(identifier, mode)
    restored = store.snapshot(*store.default())
    validated = validate_settings({"decision_policy": restored}).decision_policy
    opts = snapshot_settings(CullingSettings(workflow_version=3), validated)
    for key, value in (params or {}).items():
        assert opts.decision_policy["params"][key] == value
        if hasattr(opts, key):
            assert getattr(opts, key) == value
    for code, values in (rules or {}).items():
        assert all(opts.decision_policy["rules"][code][key] == value for key, value in values.items())
    return opts


@pytest.mark.parametrize("key,value", [
    ("minimum_eye_openness", True),
    ("duplicate_sensitivity", 101),
    ("tilt_enabled", 1),
    ("intentional_tilt_deg", float("inf")),
    ("scene_intent", "invalid"),
    ("representative", "invalid"),
    ("review_quota_percent", 16),
], ids=["ear", "duplicate", "tilt-bool", "angle", "intent", "representative", "quota"])
def test_save_and_apply_reject_invalid_policy_values(stored_profiles, key, value):
    draft = factory_snapshot()
    draft["params"][key] = value
    defaults = stored_profiles.default()
    with pytest.raises(SettingsValidationError, match=key):
        stored_profiles.save(draft, "Gu lỗi")
    with pytest.raises(SettingsValidationError, match=key):
        snapshot_settings(CullingSettings(), draft)
    assert stored_profiles.default() == defaults
    assert len(stored_profiles.choices()) == 1


@pytest.mark.parametrize("key,off,on", [
    ("minimum_eye_openness", .08, .16),
    ("eye_sensitivity", 0, 67),
    ("allow_posed_closed_eyes", True, False),
    ("subject_scope", "primary", "all"),
])
def test_eye_profile_applies_to_subject_observations(stored_profiles, tmp_path, key, off, on):
    for value, expected in ((off, "keep"), (on, "reject")):
        row = photo(tmp_path, issues=["EYES_CLOSED"])
        closed = face(left_ear=.115, right_ear=.12, left_blink_score=4.5, right_blink_score=3.7)
        row.face_evidence["face_observations"] = [closed]
        if key == "allow_posed_closed_eyes":
            closed["posed_closed"] = True
        elif key == "subject_scope":
            row.face_evidence["face_observations"].append(face(face_id="large", face_width_px=240))
        cfg = effective(stored_profiles, params={key: value})
        evaluate(row, cfg)
        assert disposition(row) == expected


@pytest.mark.parametrize("key,off,on,finding", [
    ("blur_sensitivity", 0, 67, "BLUR"),
    ("tilt_enabled", False, True, "TILT_WARNING"),
    ("intentional_tilt_deg", 25., 10., "TILT_WARNING"),
    ("dark_warning_enabled", False, True, "DARK_IMAGE"),
    ("dark_fraction", .90, .70, "DARK_IMAGE"),
    ("dark_pixel_level", 40, 50, "DARK_IMAGE"),
])
def test_camera_thresholds_use_saved_measurements(stored_profiles, tmp_path, key, off, on, finding):
    for value, expected in ((off, False), (on, True)):
        row = photo(tmp_path)
        params = {}
        if finding == "BLUR":
            row.decision.issues.add("BLUR")
            row.face_evidence["face_observations"] = [face(normalized_face_blur=.025)]
        elif finding == "TILT_WARNING":
            params["tilt_enabled"] = True
            row.quality_evidence["frame_tilt"] = {"measured_degrees": 18, "confidence": .9}
        else:
            params.update(dark_warning_enabled=True, dark_pixel_level=50, dark_fraction=.75)
            histogram = [0] * 256
            histogram[49], histogram[180] = 80, 20
            row.quality_evidence["exposure"] = {"luma_histogram": histogram}
        params[key] = value
        evaluate(row, effective(stored_profiles, params=params))
        rule = next((entry for entry in row.quality_evidence["policy_result"]["rules"]
                     if entry["code"] == finding), None)
        assert bool(rule and rule["sufficient"]) is expected


@pytest.mark.parametrize("key,clear,confirmed", [("cluster_min", 3, 2), ("cluster_gap", 8., 5.)])
def test_spatial_profile_parameters_change_outsider_evidence(stored_profiles, key, clear, confirmed):
    from otis_culling.models.spatial_group import spatial_group
    from test_spatial_group import scene

    for value, expected in ((clear, "CLEAR"), (confirmed, "CONFIRMED")):
        frame = scene([.10, .22, .72])
        assert spatial_group(frame, effective(stored_profiles, params={key: value}))["status"] == expected


@pytest.mark.parametrize("key,values,expected", [
    ("scene_intent", ("natural", "group_camera"), ("NATURAL", "GROUP")),
    ("allow_group_turned_away", (True, False), ("keep", "review")),
    ("edge_reject_min_area", (.20, .03), ("keep", "reject")),
])
def test_scene_roles_and_confirmed_findings(stored_profiles, tmp_path, key, values, expected):
    from otis_culling.models.scene_subjects import analyze_scene_subjects

    for value, result in zip(values, expected):
        row = photo(tmp_path)
        cfg = effective(stored_profiles, params={key: value})
        if key == "allow_group_turned_away":
            row.decision.issues.add("TURNED_AWAY")
            row.quality_evidence["subject_policy"] = {"intent": "GROUP"}
            evaluate(row, cfg)
            assert disposition(row) == result
        else:
            row.face_evidence["face_observations"] = [face(face_id="main", face_region=[.43, .22, .08, .11])]
            body = {"region": [.9, .32, .1, .62], "face_index": None,
                    "edge_landmarks": [{"index": 14, "point": [1.02, .55], "visibility": .9, "presence": .9}]}
            row.quality_evidence["variant_observation"] = {"status": "MEASURED", "people": [
                {"region": [.32, .18, .35, .8], "face_index": 0}, body,
            ]}
            analyze_scene_subjects([row], cfg)
            if key == "scene_intent":
                assert row.quality_evidence["effective_scene_intent"] == result
            else:
                evaluate(row, cfg)
                assert disposition(row) == result


def test_review_quota_is_applied_in_personal_soft_mode(stored_profiles, tmp_path):
    from otis_culling.culling.review_quota import apply_review_quota

    for percent, count in ((5, 1), (15, 3)):
        cfg = effective(stored_profiles, "automatic", params={"review_quota_percent": percent})
        rows = [photo(tmp_path, f"{i:02}.jpg") for i in range(20)]
        for row in rows:
            row.face_evidence["face_observations"] = [face(head_direction="SIDE")]
            row.quality_evidence["subject_context"] = {"face_ids": ["face-0"]}
            evaluate(row, cfg)
        apply_review_quota(rows, cfg)
        assert sum(disposition(row) == "review" for row in rows) == count


@pytest.mark.parametrize("key,values,expected", [
    ("duplicate_sensitivity", (0, 50), (None, "b.jpg")),
    ("representative", ("first", "quality"), ("a.jpg", "b.jpg")),
])
def test_duplicate_settings_change_real_representatives(stored_profiles, tmp_path, key, values, expected):
    from otis_culling.culling.groups import DuplicateService
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    for value, wanted in zip(values, expected):
        first, second = photo(tmp_path, "a.jpg", t=100.), photo(tmp_path, "b.jpg", t=101.)
        for row, sharpness in ((first, 60.), (second, 140.)):
            row.sharpness = sharpness
            row.phash = bytes(32)
            row.color_signature = (8., 10., 12.)
            row.source_fingerprints = capture_source_fingerprints([row.asset.path])
        DuplicateService().apply_groups([first, second], effective(stored_profiles, params={key: value}))
        assert first.quality_evidence.get("burst_v3", {}).get("representative_id") == wanted


@pytest.mark.parametrize("key,values,expected", [
    ("moment_style", ("off", "balanced"), ("REVIEW", "VARIANT")),
    ("burst_gap_s", (1.5, 2.5), ("REVIEW", "MOMENT")),
    ("keep_wide_and_close", (False, True), ("MOMENT", "REVIEW")),
])
def test_moment_controls_with_pair_evidence(stored_profiles, tmp_path, key, values, expected):
    from otis_culling.culling.burst import burst_moment
    from otis_culling.culling.moments import compare_moment
    from test_burst_rule import REVIEW, _person_photo

    a = _person_photo(tmp_path, "a.jpg", 100.)
    b = _person_photo(tmp_path, "b.jpg", 102.)
    if key == "moment_style":
        b.face_evidence["face_observations"][0]["head_direction"] = "SIDE"
    elif key == "keep_wide_and_close":
        import cv2
        import numpy as np

        b.asset.captured_at = 106.
        # Deterministic synthetic texture and zoom, passed through the real ORB consumer.
        frame = np.random.default_rng(19).integers(0, 256, (448, 448), dtype=np.uint8)
        frame = cv2.GaussianBlur(frame, (3, 3), 0)
        zoom = cv2.warpAffine(frame, cv2.getRotationMatrix2D((224, 224), 0., 1.35), (448, 448))
        a.thumbnail_png, b.thumbnail_png = (cv2.imencode(".png", data)[1].tobytes() for data in (frame, zoom))
    for value, result in zip(values, expected):
        cfg = effective(stored_profiles, params={key: value})
        finding = (compare_moment(a, b, cfg.decision_policy["params"][key], REVIEW)
                   if key == "moment_style" else burst_moment(a, b, REVIEW, cfg))
        assert finding.state == result


@pytest.mark.parametrize("code,baseline,edited", [
    ("EYE_UNCERTAIN", "keep", "review"),
    ("HEAD_DOWN_EYE", "keep", "review"),
    ("EYES_CLOSED", "reject", "review"),
    ("BLUR", "reject", "review"),
    ("BLUR_SUSPECTED_GLOBAL", "keep", "review"),
    ("DARK_IMAGE", "reject", "review"),
    ("AWAY_FROM_CAMERA", "keep", "review"),
    ("FACE_REGION_UNCERTAIN", "keep", "review"),
    ("POSSIBLE_OUTSIDER", "keep", "review"),
    ("SIMILAR_REVIEW", "keep", "review"),
    ("CONFIRMED_DUPLICATE", "reject", "review"),
    ("SAME_MOMENT", "reject", "review"),
    ("FACE_CHECK_UNAVAILABLE", "technical", "review"),
    ("MOTION_BLUR", "reject", "review"),
    ("TURNED_AWAY", "keep", "review"),
    ("EVIDENCE_UNKNOWN", "keep", "review"),
    ("EDGE_INTRUDER", "reject", "review"),
])
def test_rule_policy_controls_consume_findings(stored_profiles, tmp_path, code, baseline, edited):
    from otis_culling.models.scene_subjects import analyze_scene_subjects

    for action in (baseline, edited):
        # Upstream detector findings are inputs. The real evaluator resolves their disposition.
        row = photo(tmp_path, issues=[code])
        intent = "natural" if code == "EDGE_INTRUDER" else "group_camera"
        cfg = effective(stored_profiles, "cautious" if code == "EVIDENCE_UNKNOWN" else "automatic",
                        params={"scene_intent": intent, "allow_group_turned_away": False},
                        rules={code: {"action": action}})
        if code == "EYES_CLOSED":
            row.face_evidence["face_observations"] = [
                face(left_ear=.025, right_ear=.031, left_blink_score=4.5, right_blink_score=3.7)]
        elif code == "BLUR":
            row.face_evidence["face_observations"] = [face(normalized_face_blur=.025)]
        elif code == "DARK_IMAGE":
            row.quality_evidence["exposure"] = {"low_luma_fraction": .9}
        elif code == "POSSIBLE_OUTSIDER":
            row.quality_evidence["outsider_group"] = {"status": "CONFIRMED"}
        elif code == "SIMILAR_REVIEW":
            row.quality_evidence["burst_v3"] = {"state": "REVIEW", "review_conflict": "uncertain"}
        elif code in ("CONFIRMED_DUPLICATE", "SAME_MOMENT"):
            row.decision.auto_keep = False
            row.quality_evidence["burst_v3"] = {
                "state": "CONFIRMED" if code == "CONFIRMED_DUPLICATE" else "MOMENT",
                "representative_id": "another.jpg",
            }
        elif code == "EVIDENCE_UNKNOWN":
            row.quality_evidence["variant_observation"] = {"status": "MEASURED", "people": [
                {"region": [.3, .2, .4, .7], "orientation": "UNKNOWN", "face_index": None},
            ]}
            analyze_scene_subjects([row], cfg)
        elif code == "EDGE_INTRUDER":
            row.face_evidence["face_observations"] = [face(face_id="main", face_region=[.43, .22, .08, .11])]
            row.quality_evidence["variant_observation"] = {"status": "MEASURED", "people": [
                {"region": [.32, .18, .35, .8], "face_index": 0},
                {"region": [.9, .32, .1, .62], "face_index": None,
                 "edge_landmarks": [{"index": 14, "point": [1.02, .55], "visibility": .9, "presence": .9}]},
            ]}
            analyze_scene_subjects([row], cfg)
        evaluate(row, cfg)
        assert disposition(row) == action


def test_rule_enabled_fallback_and_manual_source_guards(stored_profiles, tmp_path):
    for enabled, expected in ((False, "keep"), (True, "review")):
        cfg = effective(stored_profiles, rules={"EYES_CLOSED": {
            "enabled": enabled, "action": "reject", "fallback": "review"}})
        row = photo(tmp_path, issues=["EYES_CLOSED"])
        evaluate(row, cfg)
        assert disposition(row) == expected
        row.decision.set_manual(True)
        evaluate(row, cfg)
        assert disposition(row) == "keep"
        row.quality_evidence["raw_evidence_v5"] = {"state": "FAILED"}
        evaluate(row, cfg)
        assert disposition(row) == "technical" and row.decision.override is True


def test_inactive_override_survives_editing_another_mode(stored_profiles):
    draft = factory_snapshot("cautious")
    draft["rules"]["EVIDENCE_UNKNOWN"]["action"] = "keep"
    saved = stored_profiles.save(draft, "Gu nhiều chế độ")
    automatic = stored_profiles.snapshot(saved, "automatic")
    assert "EVIDENCE_UNKNOWN" not in automatic["rules"]
    automatic["params"]["dark_pixel_level"] = 42
    stored_profiles.save(automatic, "Gu nhiều chế độ")
    assert stored_profiles.snapshot(saved, "cautious")["rules"]["EVIDENCE_UNKNOWN"]["action"] == "keep"
    assert stored_profiles.snapshot(saved, "cautious")["params"]["dark_pixel_level"] == 42


def test_apply_does_not_alias_the_saved_profile(stored_profiles):
    cfg = effective(stored_profiles, params={"blur_sensitivity": 33})
    saved = deepcopy(cfg.decision_policy)
    other = snapshot_settings(cfg, saved)
    other.decision_policy["params"]["blur_sensitivity"] = 80
    assert saved["params"]["blur_sensitivity"] == 33
    assert cfg.decision_policy == saved


def test_legacy_edge_action_survives_save_with_existing_safety_guard(stored_profiles, tmp_path):
    import json

    legacy = {"params": {}, "rules": {"EDGE_INTRUDER": {"action": "reject"}}}
    stored_profiles.db.execute("INSERT INTO decision_profiles VALUES(?,?,?,?)",
                               ("legacy", "Gu cũ", 3, json.dumps(legacy)))
    draft = stored_profiles.snapshot("legacy", "automatic")
    draft["params"]["eye_sensitivity"] = 61
    stored_profiles.save(draft, "Gu cũ")
    reopened = stored_profiles.snapshot("legacy", "automatic")
    validate_settings({"decision_policy": reopened})
    assert reopened["rules"]["EDGE_INTRUDER"]["action"] == "reject"
    opts = snapshot_settings(CullingSettings(workflow_version=3), reopened)
    assert opts.eye_sensitivity == 61
    row = photo(tmp_path, issues=["EDGE_INTRUDER"])
    evaluate(row, opts)
    assert disposition(row) == "keep"


@pytest.mark.parametrize("policy,count,percent,wanted", [
    ("COUNT", 2, 70, 2), ("COUNT", 4, 70, 4),
    ("PERCENT", 2, 70, 7), ("PERCENT", 2, 30, 3),
])
def test_legacy_group_quota_still_reads_selected_field(policy, count, percent, wanted):
    from otis_culling.core import keep_quota

    opts = validate_settings({"keep_policy": policy, "keep_count": count, "keep_percent": percent})
    assert keep_quota(10, opts) == wanted


def test_source_options_feed_scanner_without_mutating_source(tmp_path):
    from otis_culling.analysis import scan_folder

    subfolder = tmp_path / "sub"
    subfolder.mkdir()
    (tmp_path / "pair.jpg").write_bytes(b"jpg fixture")
    (tmp_path / "pair.cr3").write_bytes(b"raw fixture")
    (subfolder / "extra.jpg").write_bytes(b"extra fixture")
    cases = [
        ("JPG_PLUS_RAW", False, ["pair.jpg"]),
        ("JPG_PLUS_RAW", True, ["extra.jpg", "pair.jpg"]),
        ("RAW_ONLY", True, ["pair.cr3"]),
    ]
    for mode, recursive, wanted in cases:
        cfg = validate_settings({"source_mode": mode, "recursive_scan": recursive})
        rows = scan_folder(tmp_path, mode=cfg.source_mode, recursive=cfg.recursive_scan)
        assert sorted(row.path.name for row in rows) == wanted
    assert (tmp_path / "pair.cr3").read_bytes() == b"raw fixture"


def test_learning_toggle_controls_whether_studio_pitch_is_used(stored_profiles):
    from otis_culling.models.face_observations import classify_scene_faces

    base = effective(stored_profiles)
    for enabled, wanted in ((False, "OPEN"), (True, "HEAD_DOWN")):
        opts = validate_settings({"learn_preferences": enabled, "studio_pitch_deg": 10.})
        cfg = replace(base, learn_preferences=opts.learn_preferences, studio_pitch_deg=opts.studio_pitch_deg)
        observed = face(pitch=15.)
        classify_scene_faces([observed], cfg)
        assert observed["eye_status"] == wanted
