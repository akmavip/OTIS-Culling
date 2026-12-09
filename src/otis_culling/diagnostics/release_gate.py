"""Evidence gates for manual review, confirmed exports and full release."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CoverageEvidence:
    features_total: int = 40
    features_executed: int = 0
    actions_total: int = 70
    actions_executed: int = 0
    scenarios_total: int = 156
    scenarios_executed: int = 0
    model_benchmarked: bool = False
    move_fault_matrix_passed: bool = False
    golden_master_captured: bool = False
    source_parity_verified: bool = False


@dataclass(frozen=True)
class ReleaseDecision:
    ready: bool
    blockers: tuple[str, ...]
    status: str


def evaluate_coverage(evidence: CoverageEvidence) -> ReleaseDecision:
    reasons = []
    if evidence.features_total != 40 or evidence.features_executed != 40:
        reasons.append("FEATURE_COVERAGE_INCOMPLETE")
    if evidence.actions_total != 70 or evidence.actions_executed != 70:
        reasons.append("ACTION_COVERAGE_INCOMPLETE")
    if evidence.scenarios_total != 156 or evidence.scenarios_executed != 156:
        reasons.append("SCENARIO_COVERAGE_INCOMPLETE")
    if not evidence.model_benchmarked:
        reasons.append("MODEL_BENCHMARK_MISSING")
    if not evidence.move_fault_matrix_passed:
        reasons.append("MOVE_RECOVERY_NOT_VERIFIED")
    if not evidence.golden_master_captured:
        reasons.append("ORIGINAL_ORACLE_NOT_CAPTURED")
    if not evidence.golden_master_captured or not evidence.source_parity_verified:
        reasons.append("SOURCE_PARITY_UNPROVEN")
    return ReleaseDecision(not reasons, tuple(reasons),
                           "COVERAGE_COMPLETE" if not reasons else "COVERAGE_INCOMPLETE")


@dataclass(frozen=True)
class RuntimeEvidence:
    core_suite_passed: bool = False
    packaged_smoke_passed: bool = False
    source_hashes_unchanged: bool = False
    bundled_assets_verified: bool = False
    model_licenses_verified: bool = False
    model_review_only: bool = False
    model_auto_reject_enabled: bool | None = None
    copy_faults_passed: bool = False
    independent_copy_review_passed: bool = False
    packaged_copy_passed: bool = False
    production_move_enabled: bool | None = None
    move_physical_faults_passed: bool = False
    windows_signature_verified: bool = False


@dataclass(frozen=True)
class CapabilityDecision:
    status: str
    permitted_tiers: tuple[str, ...]
    export_operations: tuple[str, ...]
    full_release_ready: bool
    preview_blockers: tuple[str, ...]
    full_release_blockers: tuple[str, ...]


def evaluate_capabilities(coverage: CoverageEvidence,
                          runtime: RuntimeEvidence) -> CapabilityDecision:
    blockers = []
    required = (
        ("core_suite_passed", "CORE_SUITE_NOT_VERIFIED"),
        ("packaged_smoke_passed", "NATIVE_PACKAGE_NOT_VERIFIED"),
        ("source_hashes_unchanged", "SOURCE_PRESERVATION_NOT_VERIFIED"),
        ("bundled_assets_verified", "PACKAGED_ASSETS_NOT_VERIFIED"),
        ("model_licenses_verified", "MODEL_LICENSES_NOT_VERIFIED"),
    )
    blockers.extend(reason for field, reason in required if not getattr(runtime, field))
    if runtime.model_auto_reject_enabled is None:
        blockers.append("MODEL_AUTO_REJECT_MODE_UNVERIFIED")
    if runtime.production_move_enabled is None:
        blockers.append("PRODUCTION_MOVE_MODE_UNVERIFIED")
    if runtime.model_auto_reject_enabled and not coverage.model_benchmarked:
        blockers.append("UNVALIDATED_MODEL_AUTO_REJECT_ENABLED")
    if runtime.model_auto_reject_enabled and runtime.model_review_only:
        blockers.append("CONFLICTING_MODEL_MODES")
    if runtime.production_move_enabled and not (
            coverage.move_fault_matrix_passed and runtime.move_physical_faults_passed):
        blockers.append("UNVERIFIED_PRODUCTION_MOVE_ENABLED")

    tiers, operations = [], []
    if not blockers:
        tiers.append("MANUAL_SAFE")
        if runtime.model_review_only or coverage.model_benchmarked:
            tiers.append("AI_REVIEW_SAFE")
        if (runtime.copy_faults_passed and runtime.independent_copy_review_passed
                and runtime.packaged_copy_passed):
            tiers.append("EXPORT_SAFE")
            operations.extend(("COPY", "CONFIRMED_RECOVERY"))
            if runtime.production_move_enabled:
                operations.append("MOVE")

    full = list(evaluate_coverage(coverage).blockers)
    full.extend(blockers)
    if "EXPORT_SAFE" not in tiers:
        full.append("COPY_EXPORT_NOT_VERIFIED")
    if not runtime.production_move_enabled:
        full.append("PRODUCTION_MOVE_DISABLED")
    if not runtime.move_physical_faults_passed:
        full.append("MOVE_HARDWARE_FAULTS_UNVERIFIED")
    if not runtime.windows_signature_verified:
        full.append("WINDOWS_SIGNATURE_NOT_VERIFIED")
    full = list(dict.fromkeys(full))
    ready = not full
    status = "RELEASE_READY" if ready else tiers[-1] if tiers else "RELEASE_BLOCKED"
    return CapabilityDecision(status, tuple(tiers), tuple(operations), ready,
                              tuple(blockers), tuple(full))


def evaluate_release(coverage: CoverageEvidence, runtime: RuntimeEvidence) -> ReleaseDecision:
    """A full release also requires a verified package, runtime policy and hardware evidence."""
    decision = evaluate_capabilities(coverage, runtime)
    return ReleaseDecision(decision.full_release_ready, decision.full_release_blockers,
                           "RELEASE_READY" if decision.full_release_ready else "RELEASE_BLOCKED")
