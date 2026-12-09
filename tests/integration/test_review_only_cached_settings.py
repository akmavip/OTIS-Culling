"""Settings must not promote uncalibrated model warnings into hard rejects."""
from pathlib import Path

from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.workflows.reclassify import CachedReclassifier


def photo():
    asset = PhotoAsset("p", Path("p.jpg"), Path("."), "p.jpg")
    return PhotoAnalysis(
        asset, PhotoDecision("p", issues={"BLUR", "EYES_CLOSED"}, auto_keep=True),
        eye_status="CLOSED",
        diagnostics=["MODEL_REVIEW_ONLY_NO_AUTO_REJECT"],
    )


def test_settings_cannot_promote_review_only_findings_to_auto_rejection():
    result = CachedReclassifier().reclassify(
        [photo()], CullingSettings(duplicate_sensitivity=0)
    )[0]
    assert result.decision.is_kept
    assert result.decision.issues == {"BLUR", "EYES_CLOSED"}


def test_disabled_thresholds_clear_labels_without_overriding_manual_reject():
    record = photo()
    record.decision.set_manual(False)
    result = CachedReclassifier().reclassify(
        [record], CullingSettings(blur_sensitivity=0, eye_sensitivity=0,
                                 duplicate_sensitivity=0)
    )[0]
    assert "BLUR" not in result.decision.issues
    assert "EYES_CLOSED" not in result.decision.issues
    assert result.decision.override is False
    assert result.decision.is_kept is False


def test_unknown_and_unreadable_do_not_become_successful_keeps():
    record = photo()
    record.status = "UNREADABLE"
    result = CachedReclassifier().reclassify(
        [record], CullingSettings(duplicate_sensitivity=0)
    )[0]
    assert result.decision.auto_keep is False
