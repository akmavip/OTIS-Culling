"""CM19: document inventory never implies executable feature completion."""
from otis_culling.diagnostics.release_gate import CoverageEvidence, RuntimeEvidence, evaluate_release


def test_only_real_executed_actions_count_as_implemented():
    evidence=CoverageEvidence(
        features_total=40,features_executed=10,
        actions_total=70,actions_executed=12,
        scenarios_total=156,scenarios_executed=15,
        model_benchmarked=False,move_fault_matrix_passed=False,
        golden_master_captured=False,
    )
    decision=evaluate_release(evidence, RuntimeEvidence())
    assert decision.ready is False
    assert "FEATURE_COVERAGE_INCOMPLETE" in decision.blockers
    assert "ACTION_COVERAGE_INCOMPLETE" in decision.blockers
    assert "SCENARIO_COVERAGE_INCOMPLETE" in decision.blockers
    assert "SOURCE_PARITY_UNPROVEN" in decision.blockers


def test_release_gate_rejects_count_only_claims():
    evidence=CoverageEvidence(40,40,70,70,156,156,
                              model_benchmarked=False,move_fault_matrix_passed=False,
                              golden_master_captured=False)
    decision=evaluate_release(evidence, RuntimeEvidence())
    assert not decision.ready
    assert "MODEL_BENCHMARK_MISSING" in decision.blockers
    assert "MOVE_RECOVERY_NOT_VERIFIED" in decision.blockers
    assert "CORE_SUITE_NOT_VERIFIED" in decision.blockers
    assert "NATIVE_PACKAGE_NOT_VERIFIED" in decision.blockers
