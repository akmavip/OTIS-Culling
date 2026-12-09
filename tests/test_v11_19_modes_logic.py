"""Non-Qt tests for v11.19 T2 (modes aligned on Ít duyệt) and T3 (studio menu hidden)."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from otis_culling.core import CAUTIOUS_POSE_REVIEW, PhotoDecision, policy_disposition
from otis_culling.domain.settings import SettingsValidationError, validate_decision_policy
from otis_culling.otis_profiles import FACTORY, MODE_LABELS, MODES, factory_snapshot, mode_key
from tests.test_keep_pose_logic import _store

ROOT = Path(__file__).resolve().parents[1]


def test_automatic_not_offered_but_still_labelled():
    assert list(MODES) == ["less_review", "cautious"]
    assert MODE_LABELS["automatic"] == "Tự động" and MODE_LABELS["standard"] == "Lọc tiêu chuẩn"
    validate_decision_policy(factory_snapshot("automatic"))       # old snapshots stay valid


def test_factory_cautious_is_less_review_pipeline_plus_marker():
    _, store = _store()
    less = store.snapshot(FACTORY, "less_review")
    cautious = store.snapshot(FACTORY, "cautious")
    assert cautious == dict(less, cautious_review_version=1)
    assert cautious["mode"] == "less_review" and mode_key(cautious) == "cautious" and mode_key(less) == "less_review"
    validate_decision_policy(cautious)
    old = store.snapshot(FACTORY, "cautious", selector_version=1)   # explicit old selector: old rules
    assert old["mode"] == "cautious" and "cautious_review_version" not in old


def test_cautious_marker_scope():
    for bad in (dict(factory_snapshot("automatic"), cautious_review_version=1),
                dict(factory_snapshot("less_review"), cautious_review_version=1)):
        with pytest.raises(SettingsValidationError):
            validate_decision_policy(bad)
    _, store = _store()
    with pytest.raises(SettingsValidationError):
        validate_decision_policy(dict(store.snapshot(FACTORY, "cautious"), cautious_review_version=2))


def test_factory_options_saved_from_cautious():
    _, store = _store()
    snap = store.snapshot(FACTORY, "cautious")
    draft = dict(snap, keep_budget=dict(snap["keep_budget"], fit_mode="percent"))
    store.save_factory_delivery(draft, expected=snap)
    assert store.snapshot(FACTORY, "less_review")["keep_budget"]["fit_mode"] == "percent"
    assert store.snapshot(FACTORY, "cautious")["keep_budget"]["fit_mode"] == "percent"


def quality(action, winning, *, cautious=True, budget=None):
    profile = {"id": "otis", "version": 1, "policy_version": 1, "mode": "less_review",
               "delivery_selector_version": 4}
    if cautious:
        profile["cautious_review_version"] = 1
    q = {"policy_result": {"profile": profile, "action": action, "winning": winning, "rules": []}, "burst_v3": {}}
    if budget:
        q["keep_budget_v6"] = dict(version=8, role="reserve", cause=budget)
    return q


def decision(override=None):
    return PhotoDecision(asset_id="a", override=override, auto_keep=True)


def test_cautious_final_step():
    assert policy_disposition("OK", decision(), quality("reject", "EYES_CLOSED")) == ("review", "EYES_CLOSED")
    assert policy_disposition("OK", decision(), quality("reject", "BLUR", cautious=False)) == ("reject", "BLUR")
    assert policy_disposition("OK", decision(False), quality("reject", "BLUR")) == ("reject", "MANUAL")
    pose = quality("keep", "NO_ISSUE", budget="POSE")
    assert policy_disposition("OK", decision(), pose) == ("review", CAUTIOUS_POSE_REVIEW)
    moment = quality("keep", "NO_ISSUE", budget="MOMENT")
    assert policy_disposition("OK", decision(), moment) == ("reject", "KEEP_BUDGET_RESERVE")
    assert policy_disposition("OK", decision(), quality("keep", "NO_ISSUE", cautious=False, budget="POSE")) == (
        "reject", "KEEP_BUDGET_RESERVE")
    assert policy_disposition("OK", decision(), quality("keep", "NO_ISSUE")) == ("keep", "NO_ISSUE")


def test_labels_for_review_reason():
    from otis_culling.desktop.review_filters import LABELS, MEANINGS
    assert CAUTIOUS_POSE_REVIEW in LABELS and CAUTIOUS_POSE_REVIEW in MEANINGS


def test_notification_records_chosen_mode():
    from otis_culling.storage.notification_snapshot import result_snapshot
    _, store = _store()
    entry = SimpleNamespace(total=10, kept=5, review_count=1, rejected=4)
    settings = SimpleNamespace(decision_policy=store.snapshot(FACTORY, "cautious"))
    assert result_snapshot(entry, settings)["mode"] == "cautious"


def test_studio_menu_not_installed():                                       # T3 (OD-4)
    text = (ROOT / "src/otis_culling/desktop/otis_actions.py").read_text(encoding="utf-8")
    assert "install_studio_action(window)" not in text
    assert (ROOT / "src/otis_culling/desktop/studio_preferences.py").exists()   # data and code kept


def test_raw_quality_revision_3_all_source_modes():                         # T4
    from dataclasses import replace
    from otis_culling.otis_profiles import (enable_raw_quality_revision, raw_quality_nearby,
                                            raw_quality_revision_enabled)
    from otis_culling.domain.settings import CullingSettings as AnalysisSettings
    _, store = _store()
    base = replace(AnalysisSettings(), workflow_version=3, decision_policy=store.snapshot(FACTORY, "less_review"))
    for mode in ("JPG_PLUS_RAW", "RAW_ONLY"):
        run = enable_raw_quality_revision(replace(base, source_mode=mode))
        assert run.decision_policy["raw_quality_version"] == 3
        assert raw_quality_revision_enabled(run) and raw_quality_nearby(run)
    cautious = enable_raw_quality_revision(replace(base, decision_policy=store.snapshot(FACTORY, "cautious")))
    assert raw_quality_revision_enabled(cautious)
    for old in (1, 2):                                   # analysed runs keep their scope
        policy = dict(base.decision_policy, raw_quality_version=old)
        assert not raw_quality_revision_enabled(replace(base, source_mode="JPG_PLUS_RAW", decision_policy=policy))
        assert raw_quality_revision_enabled(replace(base, source_mode="RAW_ONLY", decision_policy=policy))
    assert raw_quality_nearby(replace(base, source_mode="RAW_ONLY",
                                      decision_policy=dict(base.decision_policy, raw_quality_version=2)))
    assert not raw_quality_nearby(replace(base, source_mode="RAW_ONLY",
                                          decision_policy=dict(base.decision_policy, raw_quality_version=1)))
    custom = replace(base, decision_policy=dict(factory_snapshot("automatic")))
    assert enable_raw_quality_revision(custom) is custom
