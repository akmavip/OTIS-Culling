"""Evaluate release and preview attestations (RELEASE_CHECKS schema 2).

From the checkout with PYTHONPATH=src, run tools/run_verified_tests.py
--output-dir docs/qa/<fresh-run>. Use its junit.xml with report_real_coverage.py
to generate docs/qa/TEST_EVIDENCE.json. Preserve the exact JUnit and FULL_SUITE
files. After reviewing native smoke, runtime modes and the remaining evidence,
write docs/qa/RELEASE_CHECKS.json in this form (placeholders are illustrative):

{
  "schema_version": 2,
  "source_fingerprints": {"<each path from source_fingerprints(root)>": "<sha256>"},
  "coverage_report_sha256": "<digest of docs/qa/TEST_EVIDENCE.json>",
  "checks": {
    "core_suite_passed": {"passed": true, "references": [
      {"path": "docs/qa/<fresh-run>/FULL_SUITE.json", "sha256": "<digest>"},
      {"path": "docs/qa/<fresh-run>/junit.xml", "sha256": "<digest>"}]},
    "model_auto_reject_enabled": {"passed": false, "references": [
      {"path": "docs/qa/<observed-model-policy>.json", "sha256": "<digest>"}]},
    "production_move_enabled": {"passed": false, "references": [
      {"path": "docs/qa/<observed-move-policy>.json", "sha256": "<digest>"}]}
  }
}

Compute checksums over the actual file bytes. Use the module's
source_fingerprints(root) for the complete fingerprint dictionary. Both mode
booleans record the observed enabled state. Add independently reviewed checks
using the same references format for the tier being claimed. For package or
signature claims, reference the exact binary and its observed native report.
Missing positive checks stay unverified. An original capture alone does not
establish source parity. --accept-preview allows a successful preview exit
while full release remains ready=false in the JSON.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, fields
from hashlib import file_digest, sha256
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

from otis_culling.diagnostics.release_gate import (
    CoverageEvidence, RuntimeEvidence, evaluate_capabilities,
)

QUALITY_CHECKS = frozenset({
    "model_benchmarked", "move_fault_matrix_passed",
    "golden_master_captured", "source_parity_verified",
})
RUNTIME_CHECKS = frozenset(field.name for field in fields(RuntimeEvidence))


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


MODE_CHECKS = frozenset({"model_auto_reject_enabled", "production_move_enabled"})
CORE_JOURNEYS = frozenset({
    "tests/e2e/test_retest_multiroot_journey.py::test_e2e_two_roots_analyze_review_undo_restart_history",
    "tests/e2e/test_retest_multiroot_journey.py::test_e2e_verified_cross_root_copy_and_blocked_move",
    "tests/ui/test_gui_model_ownership.py::test_closed_models_are_deleted_by_gui_before_worker_gc",
    "tests/ui/test_transfer_recovery_workflow.py::test_copy_recovery_previews_files_and_needs_confirmation",
    "tests/ui/test_preview_shutdown_generation.py::test_delayed_source_switch_cannot_restart_after_window_close",
})


def artifact_path(root, relative):
    if not isinstance(relative, str) or not relative or Path(relative).anchor:
        raise ValueError(f"UNSAFE_ARTIFACT_PATH:{relative}")
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"UNSAFE_ARTIFACT_PATH:{relative}")
    return path


def source_fingerprints(root: Path) -> dict[str, str]:
    root = root.resolve()
    paths = {p for folder in ("src", "tools", "tests") for p in (root / folder).rglob("*.py")}
    paths.update((root / "src").rglob("*.sql"))
    paths.update((root / "tools").rglob("*.ps1"))
    for name in ("launch.py", "pyproject.toml", "OTIS_CULLING.spec",
                 "requirements-windows-build.txt", "docs/qa/verified_qt_actions.json"):
        if (root / name).is_file():
            paths.add(root / name)
    paths.update(path for path in (root / "assets" / "models").glob("*") if path.is_file())
    names = sorted(path.relative_to(root).as_posix() for path in paths)
    return {name: digest(artifact_path(root, name)) for name in names}


def _verified_checks(root, data):
    issues, verified = [], {}
    if not isinstance(data, dict) or data.get("schema_version") != 2:
        return {}, ["UNSUPPORTED_RELEASE_CHECK_SCHEMA"]
    expected = source_fingerprints(root)
    if not expected or data.get("source_fingerprints") != expected:
        return {}, ["RELEASE_SOURCE_CHANGED"]
    rows = data["checks"]
    if not isinstance(rows, dict):
        raise ValueError("INVALID_CHECK_LIST")
    for name in sorted(MODE_CHECKS - rows.keys()):
        issues.append("MODE_NOT_ATTESTED:" + name)
    for name, row in rows.items():
        if (name not in RUNTIME_CHECKS | QUALITY_CHECKS or not isinstance(row, dict)
                or type(row.get("passed")) is not bool):
            issues.append("INVALID_CHECK:" + name)
            continue
        if row["passed"] or name in MODE_CHECKS:
            references = row.get("references")
            if not isinstance(references, list) or not references:
                issues.append("MISSING_ARTIFACT:" + name)
                continue
            for ref in references:
                candidate = artifact_path(root, ref["path"])
                if not candidate.is_file() or digest(candidate) != ref["sha256"]:
                    issues.append("ARTIFACT_HASH_MISMATCH:" + ref["path"])
        verified[name] = row["passed"]
    return ({}, issues) if issues else (verified, [])


INVALID_EVIDENCE = (OSError, ValueError, TypeError, KeyError, ET.ParseError)


def load_verified_checks(root: Path, path: Path) -> tuple[dict[str, bool], list[str]]:
    try:
        return _verified_checks(root.resolve(), json.loads(path.read_bytes()))
    except INVALID_EVIDENCE as exc:
        return {}, [str(exc)]


def _source_tree_digest(root):
    source = root / "src" / "otis_culling"
    result = sha256()
    for path in sorted(source.rglob("*.py")):
        result.update(path.relative_to(source).as_posix().encode("utf-8") + b"\0")
        result.update(bytes.fromhex(digest(artifact_path(root, path.relative_to(root).as_posix()))))
    return result.hexdigest()


def _clean_core_junit(root, checks, expected_hash):
    refs = checks["checks"]["core_suite_passed"]["references"]
    artifacts = {ref["path"]: ref["sha256"] for ref in refs}
    inventories = [name for name in artifacts if Path(name).name == "FULL_SUITE.json"]
    if len(inventories) != 1:
        return False
    inventory_name = inventories[0]
    inventory_bytes = artifact_path(root, inventory_name).read_bytes()
    if sha256(inventory_bytes).hexdigest() != artifacts[inventory_name]:
        return False
    record = json.loads(inventory_bytes)
    if not isinstance(record, dict):
        return False
    nodeids = record.get("nodeids")
    if (record.get("schema_version") != 1 or record.get("scope") != "tests"
            or record.get("status") != "COMPLETE" or type(record.get("exit_code")) is not int
            or record["exit_code"] != 0 or record.get("deselected") != []
            or record.get("source_fingerprints_before") != checks["source_fingerprints"]
            or record.get("source_fingerprints_after") != checks["source_fingerprints"]
            or record.get("junit_sha256") != expected_hash or not isinstance(nodeids, list)
            or not all(isinstance(n, str) and n.startswith("tests/") and "::" in n for n in nodeids)):
        return False
    expected = set(nodeids)
    if len(expected) != len(nodeids) or not CORE_JOURNEYS <= expected:
        return False
    junit_name = (Path(inventory_name).parent / "junit.xml").as_posix()
    if not expected_hash or artifacts.get(junit_name) != expected_hash:
        return False
    payload = artifact_path(root, junit_name).read_bytes()
    if sha256(payload).hexdigest() != expected_hash:
        return False
    document = ET.fromstring(payload)
    if document.tag not in ("testsuite", "testsuites") or document.findall(".//failure") or document.findall(".//error"):
        return False
    seen, passed = set(), set()
    for case in document.findall(".//testcase"):
        properties = case.findall("./properties/property[@name='nodeid']")
        if len(properties) != 1:
            return False
        nodeid = properties[0].get("value")
        if nodeid in seen or nodeid not in expected:
            return False
        if nodeid in CORE_JOURNEYS:
            module, name = nodeid.split("::")
            if (case.get("classname"), case.get("name")) != (module[:-3].replace("/", "."), name):
                return False
        seen.add(nodeid)
        if case.find("skipped") is None:
            passed.add(nodeid)
    return seen == expected and CORE_JOURNEYS <= passed


def evaluate(worktree: Path, checks_path: Path | None = None) -> dict:
    root = worktree.resolve()
    verified, errors = {}, []
    coverage = CoverageEvidence()
    try:
        checks_file = checks_path or artifact_path(root, "docs/qa/RELEASE_CHECKS.json")
        checks = json.loads(checks_file.read_bytes())
        verified, errors = _verified_checks(root, checks)
        if not errors:
            payload = artifact_path(root, "docs/qa/TEST_EVIDENCE.json").read_bytes()
            if sha256(payload).hexdigest() != checks.get("coverage_report_sha256"):
                errors.append("COVERAGE_REPORT_CHANGED")
            else:
                report = json.loads(payload)
                provenance = report["provenance"]
                if provenance["source_tree_sha256"] != _source_tree_digest(root):
                    errors.append("COVERAGE_SOURCE_CHANGED")
                if verified.get("core_suite_passed") and not _clean_core_junit(root, checks, provenance["junit_sha256"]):
                    errors.append("CORE_JUNIT_NOT_CLEAN_OR_INCOMPLETE")
                coverage = CoverageEvidence(
                    features_total=report["source_features"], features_executed=report["feature_executed_pass"],
                    actions_total=report["source_actions"], actions_executed=report["action_executed_pass"],
                    scenarios_total=report["source_scenarios"], scenarios_executed=report["scenarios_executed_pass"],
                    **{name: verified.get(name, False) for name in QUALITY_CHECKS},
                )
    except INVALID_EVIDENCE as exc:
        errors.append(str(exc))
    runtime = RuntimeEvidence(**{name: flag for name, flag in verified.items()
                                if name in RUNTIME_CHECKS and not errors})
    decision = evaluate_capabilities(coverage, runtime)
    return {
        **asdict(decision), "ready": decision.full_release_ready,
        "blockers": list(decision.full_release_blockers),
        "evidence_errors": errors,
        "coverage": asdict(coverage), "runtime": asdict(runtime),
        "note": "EXPORT_SAFE applies only to the listed operations; it is not source parity or full release.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--checks", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--accept-preview", action="store_true",
                        help="Return exit 0 for a proved preview tier while keeping ready=false")
    args = parser.parse_args()
    output = evaluate(Path(__file__).resolve().parents[1], args.checks)
    rendered = json.dumps(output, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered)
    permitted = output["ready"] or args.accept_preview and bool(output["permitted_tiers"])
    sys.exit(0 if permitted else 2)
