import json
import sqlite3

from otis_culling.core import CullingSettings
from otis_culling.otis_profiles import (ALL_MODES, MODE_LABELS, MODES, PARAMS, RULES, ProfileStore,
                                        factory_snapshot)


def test_three_visible_modes_and_new_params():
    assert list(MODES) == ["less_review", "cautious"]   # v11.19 T2: Tự động merged into Ít duyệt
    assert MODE_LABELS["automatic"] == "Tự động" and "automatic" in ALL_MODES
    assert MODE_LABELS["cautious"] == "Thận trọng" and "cautious" in ALL_MODES
    assert PARAMS["review_quota_percent"] == 10 and PARAMS["burst_gap_s"] == 2.0
    assert PARAMS["keep_wide_and_close"] is False and PARAMS["allow_group_turned_away"] is True
    assert PARAMS["allow_posed_closed_eyes"] is True and PARAMS["dark_warning_enabled"] is True
    assert {"MOTION_BLUR", "TURNED_AWAY", "EDGE_INTRUDER", "TILT_WARNING", "FACE_NOT_VISIBLE"} <= set(RULES)


def test_factory_actions():
    auto = factory_snapshot("automatic")["rules"]
    assert {k for k, r in auto.items() if r["action"] == "reject"} == {
        "EYES_CLOSED", "BLUR", "MOTION_BLUR", "DARK_IMAGE", "CONFIRMED_DUPLICATE", "SAME_MOMENT", "EDGE_INTRUDER"}
    assert auto["TURNED_AWAY"]["action"] == "review" and auto["SIMILAR_REVIEW"]["action"] == "review"
    assert auto["EDGE_INTRUDER"]["action"] == "reject"
    assert factory_snapshot("automatic", policy_version=0)["rules"]["EDGE_INTRUDER"]["action"] == "keep"
    for mode, recipe, review, reject, quota in (
        ("automatic", 1, {"SIMILAR_REVIEW", "TURNED_AWAY"},
         {"EYES_CLOSED", "BLUR", "MOTION_BLUR", "DARK_IMAGE", "EDGE_INTRUDER"}, "soft"),
        ("standard", 1, {"SIMILAR_REVIEW", "TURNED_AWAY"},
         {"EYES_CLOSED", "BLUR", "MOTION_BLUR", "DARK_IMAGE", "EDGE_INTRUDER"}, "hard"),
        ("cautious", 1, set(RULES) - {"CONFIRMED_DUPLICATE", "SAME_MOMENT", "FACE_CHECK_UNAVAILABLE"},
         set(), "none"),
        ("less_review", 0, {"EYES_CLOSED", "BLUR", "MOTION_BLUR", "DARK_IMAGE", "POSSIBLE_OUTSIDER",
                            "FACE_NOT_VISIBLE", "FACE_REGION_UNCERTAIN", "AWAY_FROM_CAMERA",
                            "SIMILAR_REVIEW", "TURNED_AWAY"}, set(), "soft"),
        ("less_review", 1, set(),
         {"EYES_CLOSED", "BLUR", "MOTION_BLUR", "DARK_IMAGE", "EDGE_INTRUDER"}, "none"),
    ):
        options = {} if recipe else {"less_review_policy_version": recipe}
        snapshot = factory_snapshot(mode, **options)
        assert snapshot["params"] == PARAMS
        assert snapshot["params"]["burst_gap_s"] == 2.0
        assert snapshot["params"]["review_quota_percent"] == 10
        assert snapshot.get("variant_policy_version", 0) == 0
        assert snapshot["quota_strategy"] == quota
        assert set(snapshot["rules"]) == (set(RULES) if mode == "cautious" else set(RULES) - {"EVIDENCE_UNKNOWN"})
        for key, rule in snapshot["rules"].items():
            expected = ("reject" if key in reject | {"CONFIRMED_DUPLICATE", "SAME_MOMENT"}
                        else "technical" if key == "FACE_CHECK_UNAVAILABLE"
                        else "review" if key in review else "keep")
            assert rule == {"enabled": True, "action": expected, "fallback": "keep"}


def test_legacy_cautious_snapshot_and_unknown_rules_load():
    db = sqlite3.connect(":memory:")
    store = ProfileStore(db, CullingSettings())
    payload = json.dumps({"params": {}, "rules": {"OLD_REMOVED_RULE": {"action": "review"}}})
    db.execute("INSERT INTO decision_profiles VALUES('p1','Cũ',1,?)", (payload,))
    snap = store.snapshot("p1", "cautious")
    assert "OLD_REMOVED_RULE" not in snap["rules"] and snap["mode"] == "cautious"


def test_legacy_cautious_policy_passes_settings_validation():
    from otis_culling.domain.settings import validate_settings
    restored = validate_settings({"decision_policy": factory_snapshot("cautious")})
    assert restored.decision_policy["mode"] == "cautious"
