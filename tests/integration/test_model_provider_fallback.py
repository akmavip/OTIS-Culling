"""CM08: missing/invalid manifests block automatic model use."""
from hashlib import sha256
import json

from otis_culling.models.manifest import ModelManifest, verify_model_manifest


def test_missing_manifest_blocks_enabled_provider(tmp_path):
    weight=tmp_path/"face.task"
    weight.write_bytes(b"synthetic untrusted")
    result=verify_model_manifest(weight)
    assert not result.approved
    assert result.diagnostic=="MODEL_MANIFEST_MISSING"


def test_licensed_and_hashed_manifest_allows_research_adapter_only(tmp_path):
    weight=tmp_path/"face.task"
    weight.write_bytes(b"licensed synthetic")
    manifest={
        "model_id":"synthetic-test",
        "sha256":sha256(weight.read_bytes()).hexdigest(),
        "license":"MIT",
        "preprocess_version":"v1",
    }
    (tmp_path/"face.task.manifest.json").write_text(json.dumps(manifest),encoding="utf8")
    result=verify_model_manifest(weight)
    assert result.approved
    assert result.manifest.model_id=="synthetic-test"
    weight.write_bytes(b"tampered")
    assert verify_model_manifest(weight).diagnostic=="MODEL_HASH_MISMATCH"
