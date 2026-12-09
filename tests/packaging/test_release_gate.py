"""CM20: no stale EXE or synthetic model tests may claim release readiness."""
from otis_culling.diagnostics.release_gate import CoverageEvidence, RuntimeEvidence, evaluate_release


def test_full_evidence_can_pass_but_missing_any_critical_gate_fails():
    all_ok=CoverageEvidence(40,40,70,70,156,156,
                           model_benchmarked=True,move_fault_matrix_passed=True,
                           golden_master_captured=True,source_parity_verified=True)
    from otis_culling.diagnostics.release_gate import evaluate_coverage
    assert evaluate_coverage(all_ok).status == "COVERAGE_COMPLETE"
    assert not evaluate_release(all_ok, RuntimeEvidence()).ready
    for key in ("model_benchmarked","move_fault_matrix_passed","golden_master_captured"):
        data=vars(all_ok).copy()
        data[key]=False
        assert not evaluate_coverage(CoverageEvidence(**data)).ready


def test_default_policy_fails_closed():
    assert not evaluate_release(CoverageEvidence(), RuntimeEvidence()).ready
