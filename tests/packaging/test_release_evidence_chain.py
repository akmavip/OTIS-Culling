"""Synthetic artifacts exercise the release verifier, not application quality."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("gate_tool", ROOT / "tools" / "release_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

CASES = [
    "tests/e2e/test_retest_multiroot_journey.py::test_e2e_two_roots_analyze_review_undo_restart_history",
    "tests/e2e/test_retest_multiroot_journey.py::test_e2e_verified_cross_root_copy_and_blocked_move",
    "tests/ui/test_gui_model_ownership.py::test_closed_models_are_deleted_by_gui_before_worker_gc",
    "tests/ui/test_transfer_recovery_workflow.py::test_copy_recovery_previews_files_and_needs_confirmation",
    "tests/ui/test_preview_shutdown_generation.py::test_delayed_source_switch_cannot_restart_after_window_close",
    "tests/unit/test_example.py::test_other",
]


def dump(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def example(root, *, junit_ids=None, inventory_status="COMPLETE"):
    qa = root / "docs" / "qa"
    qa.mkdir(parents=True)
    test = root / "tests" / "unit" / "test_example.py"
    test.parent.mkdir(parents=True)
    test.write_text("def test_other(): pass", encoding="utf-8")
    source = root / "src" / "otis_culling" / "example.py"
    source.parent.mkdir(parents=True)
    source.write_text("VERSION = 1", encoding="utf-8")
    suite = ET.Element("testsuite")
    for node in CASES if junit_ids is None else junit_ids:
        path, name = node.split("::")
        case = ET.SubElement(suite, "testcase", classname=path[:-3].replace("/", "."), name=name)
        ET.SubElement(ET.SubElement(case, "properties"), "property", name="nodeid", value=node)
    junit = qa / "junit.xml"
    ET.ElementTree(suite).write(junit)
    hashes = gate.source_fingerprints(root)
    inventory = qa / "FULL_SUITE.json"
    dump(inventory, {"schema_version": 1, "scope": "tests", "status": inventory_status, "exit_code": 0,
                     "source_fingerprints_before": hashes, "source_fingerprints_after": hashes,
                     "nodeids": CASES, "deselected": [], "junit_sha256": gate.digest(junit)})
    report = qa / "TEST_EVIDENCE.json"
    dump(report, {"source_features": 40, "feature_executed_pass": 0,
                  "source_actions": 70, "action_executed_pass": 0,
                  "source_scenarios": 156, "scenarios_executed_pass": 0,
                  "provenance": {"source_tree_sha256": gate._source_tree_digest(root),
                                 "junit_sha256": gate.digest(junit)}})
    observed = qa / "fixture.json"
    dump(observed, {"description": "synthetic review record"})
    def ref(p):
        return {"path": p.relative_to(root).as_posix(), "sha256": gate.digest(p)}
    checks = {name: {"passed": True, "references": [ref(observed)]} for name in (
        "packaged_smoke_passed", "source_hashes_unchanged", "bundled_assets_verified",
        "model_licenses_verified", "model_review_only", "copy_faults_passed",
        "independent_copy_review_passed", "packaged_copy_passed")}
    for name in ("model_auto_reject_enabled", "production_move_enabled"):
        checks[name] = {"passed": False, "references": [ref(observed)]}
    checks["core_suite_passed"] = {"passed": True, "references": [ref(junit), ref(inventory)]}
    path = qa / "RELEASE_CHECKS.json"
    dump(path, {"schema_version": 2, "coverage_report_sha256": gate.digest(report),
                "source_fingerprints": hashes, "checks": checks})
    return path


def test_hash_bound_full_suite_allows_only_observed_preview(tmp_path):
    example(tmp_path)
    result = gate.evaluate(tmp_path)
    assert result["status"] == "EXPORT_SAFE", result["evidence_errors"]
    assert not result["ready"] and result["export_operations"] == ("COPY", "CONFIRMED_RECOVERY")


@pytest.mark.parametrize("bad_ids", [CASES[:-1], [s.replace("tests/ui/", "tests/unrelated/") for s in CASES],
                                    CASES + [CASES[-1]]])
def test_focused_wrong_qualified_or_duplicate_junit_is_blocked(tmp_path, bad_ids):
    example(tmp_path, junit_ids=bad_ids)
    assert "CORE_JUNIT_NOT_CLEAN_OR_INCOMPLETE" in gate.evaluate(tmp_path)["evidence_errors"]


def test_running_inventory_surviving_interruption_is_blocked(tmp_path):
    example(tmp_path, inventory_status="RUNNING")
    assert "CORE_JUNIT_NOT_CLEAN_OR_INCOMPLETE" in gate.evaluate(tmp_path)["evidence_errors"]


def test_changed_coverage_or_tests_invalidate_review(tmp_path):
    checks = example(tmp_path)
    report = checks.with_name("TEST_EVIDENCE.json")
    old = report.read_bytes()
    data = json.loads(old)
    data["feature_executed_pass"] = 40
    dump(report, data)
    assert "COVERAGE_REPORT_CHANGED" in gate.evaluate(tmp_path)["evidence_errors"]
    report.write_bytes(old)
    (tmp_path / "tests/unit/test_example.py").write_text("# changed test")
    assert "RELEASE_SOURCE_CHANGED" in gate.evaluate(tmp_path)["evidence_errors"]


@pytest.mark.parametrize("mode", ["production_move_enabled", "model_auto_reject_enabled"])
def test_unknown_or_unreferenced_false_mode_blocks(tmp_path, mode):
    path = example(tmp_path)
    data = json.loads(path.read_text())
    data["checks"][mode]["references"] = []
    dump(path, data)
    assert "MISSING_ARTIFACT:" + mode in gate.evaluate(tmp_path)["evidence_errors"]
    del data["checks"][mode]
    dump(path, data)
    assert "MODE_NOT_ATTESTED:" + mode in gate.evaluate(tmp_path)["evidence_errors"]


def test_verified_runner_captures_entire_real_collection(tmp_path, monkeypatch):
    import shutil
    scripts = tmp_path / "tools"
    scripts.mkdir()
    for name in ("run_verified_tests.py", "release_gate.py"):
        shutil.copy2(ROOT / "tools" / name, scripts / name)
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("def test_one(): pass\ndef test_two(): pass\n")
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k one")
    out = tmp_path / "qa"
    run = subprocess.run([sys.executable, str(scripts / "run_verified_tests.py"),
                          "--output-dir", str(out)], cwd=tmp_path, capture_output=True, timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr
    inventory = json.loads((out / "FULL_SUITE.json").read_text())
    expected = {"tests/test_a.py::test_one", "tests/test_a.py::test_two"}
    assert set(inventory["nodeids"]) == expected
    assert inventory["status"] == "COMPLETE" and inventory["exit_code"] == 0
    assert inventory["junit_sha256"] == gate.digest(out / "junit.xml")
    assert {p.get("value") for p in ET.parse(out / "junit.xml").findall(
        ".//testcase/properties/property[@name='nodeid']")} == expected


def test_critical_test_metadata_must_match_qualified_id(tmp_path):
    checks = example(tmp_path)
    suite_path = checks.with_name("junit.xml")
    suite = ET.parse(suite_path)
    suite.find(".//testcase").set("classname", "tests.unrelated")
    suite.write(suite_path)
    expected = gate.digest(suite_path)
    inventory_path = checks.with_name("FULL_SUITE.json")
    inventory = json.loads(inventory_path.read_text())
    inventory["junit_sha256"] = expected
    dump(inventory_path, inventory)
    report_path = checks.with_name("TEST_EVIDENCE.json")
    report = json.loads(report_path.read_text())
    report["provenance"]["junit_sha256"] = expected
    dump(report_path, report)
    data = json.loads(checks.read_text())
    data["coverage_report_sha256"] = gate.digest(report_path)
    for ref in data["checks"]["core_suite_passed"]["references"]:
        ref["sha256"] = gate.digest(tmp_path / ref["path"])
    dump(checks, data)
    assert "CORE_JUNIT_NOT_CLEAN_OR_INCOMPLETE" in gate.evaluate(tmp_path)["evidence_errors"]
