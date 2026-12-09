"""The independent content-key contract for raw V5 observations."""
from pathlib import Path
import hashlib
import importlib
import os

import pytest

from otis_culling.sources.fingerprints import capture_source_fingerprints


def observation_key(*args, **kwargs):
    module = importlib.import_module("otis_culling.storage.observation_cache")
    return module.observation_key(*args, **kwargs)


def fingerprint(content):
    return {"sha256": hashlib.sha256(content).hexdigest(), "size_bytes": len(content), "mtime_ns": 10}


@pytest.fixture
def signature():
    return {
        "raw_schema": 1,
        "provider": {"face": "cpu"},
        "models": {"face": "a" * 64},
        "preprocess": {"face": "upright-v1"},
        "settings": {"precision": 3},
    }


def test_family_relocation_and_sidecar_order_do_not_change_key(signature):
    before = {"old.jpg": fingerprint(b"photo"), "old.xmp": fingerprint(b"edit"),
              "old.raw": fingerprint(b"negative")}
    after = {"moved/extra.raw": dict(before["old.raw"], mtime_ns=400),
             "moved/picture.jpg": dict(before["old.jpg"], mtime_ns=500),
             "moved/extra.xmp": dict(before["old.xmp"], mtime_ns=600)}
    first = observation_key(before, signature, family=("old.jpg", "old.xmp", "old.raw"))
    reordered_signature = dict(reversed(list(signature.items())))
    assert first == observation_key(after, reordered_signature,
                                    family=("moved/picture.jpg", "moved/extra.raw", "moved/extra.xmp"))
    assert len(first) == 64


def test_primary_role_and_sidecar_multiplicity_are_preserved(signature):
    family = ("photo.jpg", "photo.raw")
    fingerprints = {family[0]: fingerprint(b"photo"), family[1]: fingerprint(b"raw")}
    original = observation_key(fingerprints, signature, family=family)
    assert original != observation_key(fingerprints, signature, family=tuple(reversed(family)))
    fingerprints["duplicate.raw"] = fingerprints["photo.raw"]
    assert original != observation_key(fingerprints, signature, family=(*family, "duplicate.raw"))


@pytest.mark.parametrize("member", ["primary", "companion"])
def test_same_size_and_mtime_but_changed_bytes_invalidate_key(tmp_path, signature, member):
    family = (tmp_path / "photo.jpg", tmp_path / "photo.xmp")
    for path in family:
        path.write_bytes(b"original")
    before = capture_source_fingerprints(family)
    changed = family[member == "companion"]
    time = changed.stat()
    changed.write_bytes(b"modified")
    os.utime(changed, ns=(time.st_atime_ns, time.st_mtime_ns))
    after = capture_source_fingerprints(family)
    assert before[str(changed)]["size_bytes"] == after[str(changed)]["size_bytes"]
    assert before[str(changed)]["mtime_ns"] == after[str(changed)]["mtime_ns"]
    assert observation_key(before, signature, family=family) != observation_key(after, signature, family=family)


@pytest.mark.parametrize("field,value", [
    ("raw_schema", 2), ("provider", {"face": "gpu"}), ("models", {"face": "b" * 64}),
    ("preprocess", {"face": "upright-v2"}), ("settings", {"precision": 4}),
])
def test_measurement_identity_changes_key(signature, field, value):
    family = (Path("photo.jpg"),)
    fingerprints = {str(family[0]): fingerprint(b"data")}
    old = observation_key(fingerprints, signature, family=family)
    assert old != observation_key(fingerprints, dict(signature, **{field: value}), family=family)


@pytest.mark.parametrize("family", [(), ("photo.jpg", "missing.xmp"), ("photo.jpg", "photo.jpg"), ("other.jpg",)])
def test_incomplete_or_ambiguous_family_is_refused(signature, family):
    with pytest.raises(ValueError):
        observation_key({"photo.jpg": fingerprint(b"data")}, signature, family=family)


@pytest.mark.parametrize("value", [None, "0" * 63, "g" * 64, "0" * 64 + "\n", 42])
def test_missing_or_malformed_member_hash_is_refused(signature, value):
    with pytest.raises(ValueError):
        observation_key({"photo.jpg": {"sha256": value}}, signature, family=("photo.jpg",))


def test_missing_schema_and_nonfinite_measurement_settings_are_refused(signature):
    fingerprints = {"photo.jpg": fingerprint(b"data")}
    without_schema = dict(signature)
    without_schema.pop("raw_schema")
    with pytest.raises(ValueError):
        observation_key(fingerprints, without_schema, family=("photo.jpg",))
    with pytest.raises(ValueError):
        observation_key(fingerprints, dict(signature, settings={"precision": float("nan")}), family=("photo.jpg",))
