"""Release attestations must retain exact source and artifact provenance."""
import importlib.util
import json
from hashlib import sha256
from pathlib import Path

import pytest

_MODULE = Path(__file__).resolve().parents[2] / "tools" / "release_gate.py"
_spec = importlib.util.spec_from_file_location("release_gate_tool", _MODULE)
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)


def _root(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("version = 1\n", encoding="utf-8")
    qa = tmp_path / "docs" / "qa"
    qa.mkdir(parents=True)
    artifact = qa / "observed.json"
    artifact.write_text('{"status": "PASS"}', encoding="utf-8")
    payload = {
        "schema_version": 2, "source_fingerprints": tool.source_fingerprints(tmp_path),
        "checks": {"packaged_smoke_passed": {"passed": True, "references": [
            {"path": "docs/qa/observed.json", "sha256": sha256(artifact.read_bytes()).hexdigest()}
        ]}},
    }
    for mode in ("production_move_enabled", "model_auto_reject_enabled"):
        payload["checks"][mode] = {"passed": False, "references": list(
            payload["checks"]["packaged_smoke_passed"]["references"])}
    checks = qa / "RELEASE_CHECKS.json"
    checks.write_text(json.dumps(payload), encoding="utf-8")
    return checks, artifact, payload


def test_verified_checks_require_unchanged_source_and_artifacts(tmp_path):
    checks, artifact, payload = _root(tmp_path)
    verified, issues = tool.load_verified_checks(tmp_path, checks)
    assert not issues
    assert verified == {"packaged_smoke_passed": True, "production_move_enabled": False,
                        "model_auto_reject_enabled": False}
    artifact.write_text('{"status":"FAIL"}', encoding="utf-8")
    verified, issues = tool.load_verified_checks(tmp_path, checks)
    assert not verified
    assert "ARTIFACT_HASH_MISMATCH:docs/qa/observed.json" in issues


def test_changed_sources_invalidate_previous_attestations(tmp_path):
    checks, _, _ = _root(tmp_path)
    (tmp_path / "src" / "app.py").write_text("version = 2\n", encoding="utf-8")
    verified, issues = tool.load_verified_checks(tmp_path, checks)
    assert not verified
    assert "RELEASE_SOURCE_CHANGED" in issues


def test_true_flags_without_evidence_cannot_open_a_release_gate(tmp_path):
    checks, _, payload = _root(tmp_path)
    payload["checks"]["packaged_smoke_passed"]["references"] = []
    checks.write_text(json.dumps(payload), encoding="utf-8")
    verified, issues = tool.load_verified_checks(tmp_path, checks)
    assert not verified
    assert "MISSING_ARTIFACT:packaged_smoke_passed" in issues


def test_outside_artifact_is_not_accepted_even_with_matching_hash(tmp_path):
    checks, _, payload = _root(tmp_path)
    payload["checks"]["packaged_smoke_passed"]["references"][0]["path"] = "../outside.json"
    checks.write_text(json.dumps(payload), encoding="utf-8")
    verified, issues = tool.load_verified_checks(tmp_path, checks)
    assert not verified
    assert "UNSAFE_ARTIFACT_PATH:../outside.json" in issues


@pytest.mark.parametrize("relative", ["src/otis_culling/storage/migrations/0001.sql",
                                      "tools/smoke_windows_package.ps1"])
def test_changed_runtime_schema_or_smoke_script_invalidates_full_proof(tmp_path, relative):
    checks, _, payload = _root(tmp_path)
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("first", encoding="utf-8")
    payload["source_fingerprints"] = tool.source_fingerprints(tmp_path)
    checks.write_text(json.dumps(payload), encoding="utf-8")
    assert not tool.load_verified_checks(tmp_path, checks)[1]
    path.write_text("second", encoding="utf-8")
    assert tool.load_verified_checks(tmp_path, checks) == ({}, ["RELEASE_SOURCE_CHANGED"])
