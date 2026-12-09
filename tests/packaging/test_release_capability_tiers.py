"""A usable preview must not be advertised as full source/model/MOVE parity."""
from dataclasses import replace

from otis_culling.diagnostics.release_gate import (
    CoverageEvidence, RuntimeEvidence, evaluate_capabilities, evaluate_release,
)


def _runtime():
    return RuntimeEvidence(
        core_suite_passed=True, packaged_smoke_passed=True,
        source_hashes_unchanged=True, bundled_assets_verified=True,
        model_licenses_verified=True, model_review_only=True,
        copy_faults_passed=True, independent_copy_review_passed=True,
        packaged_copy_passed=True, production_move_enabled=False, model_auto_reject_enabled=False,
    )


def _coverage():
    return CoverageEvidence(40,40,70,70,156,156,
                            model_benchmarked=True, move_fault_matrix_passed=True,
                            golden_master_captured=True, source_parity_verified=True)


def test_capturing_original_with_observed_differences_does_not_prove_parity():
    decision = evaluate_release(replace(_coverage(), source_parity_verified=False), _runtime())
    assert not decision.ready
    assert "SOURCE_PARITY_UNPROVEN" in decision.blockers


def test_verified_copy_preview_is_distinct_from_full_release():
    decision = evaluate_capabilities(CoverageEvidence(golden_master_captured=True), _runtime())
    assert decision.status == "EXPORT_SAFE"
    assert decision.permitted_tiers == ("MANUAL_SAFE", "AI_REVIEW_SAFE", "EXPORT_SAFE")
    assert decision.export_operations == ("COPY", "CONFIRMED_RECOVERY")
    assert not decision.full_release_ready
    assert "MODEL_BENCHMARK_MISSING" in decision.full_release_blockers
    assert "SOURCE_PARITY_UNPROVEN" in decision.full_release_blockers


def test_unvalidated_auto_reject_or_unverified_move_blocks_the_preview():
    for unsafe in (
        replace(_runtime(), model_auto_reject_enabled=True, model_review_only=False),
        replace(_runtime(), production_move_enabled=True),
    ):
        result = evaluate_capabilities(CoverageEvidence(), unsafe)
        assert result.status == "RELEASE_BLOCKED"
        assert not result.permitted_tiers


def test_package_failures_are_not_hidden_by_complete_unit_coverage():
    for field in ("core_suite_passed", "packaged_smoke_passed", "source_hashes_unchanged",
                  "bundled_assets_verified", "model_licenses_verified"):
        result = evaluate_capabilities(_coverage(), replace(_runtime(), **{field: False}))
        assert result.status == "RELEASE_BLOCKED"
        assert not result.permitted_tiers


def test_unsigned_package_cannot_be_full_signed_release():
    decision = evaluate_capabilities(_coverage(), _runtime())
    assert not decision.full_release_ready
    assert "WINDOWS_SIGNATURE_NOT_VERIFIED" in decision.full_release_blockers
    signed = evaluate_capabilities(_coverage(), replace(
        _runtime(), windows_signature_verified=True, production_move_enabled=True,
        move_physical_faults_passed=True))
    assert signed.full_release_ready
    assert signed.status == "RELEASE_READY"


def test_no_evidence_has_no_permitted_release_tier():
    result = evaluate_capabilities(CoverageEvidence(), RuntimeEvidence())
    assert result.status == "RELEASE_BLOCKED"
    assert not result.permitted_tiers
