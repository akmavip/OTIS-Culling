"""T-EDGE-E32: legacy hash metrics never enter the versioned pHash256 cache."""
from dataclasses import asdict
from hashlib import sha256
import json
import os

from PIL import Image

from otis_culling import __version__, engine
from otis_culling.core import CullingSettings
from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore


class ReviewProvider:
    review_only = True
    model_diagnostic = None

    def __init__(self):
        self.calls = 0

    def analyze(self, rgb):
        self.calls += 1
        return {
            "eye_status": "UNKNOWN", "face_count": 0, "issues": [],
            "face_regions": [], "diagnostics": [],
        }


def fixture_source(tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    for index in range(3):
        Image.new("RGB", (80, 60), (50 + 40 * index, 90, 120)).save(source / f"{index}.png")
    return source


def hashes(source):
    return {path.name: sha256(path.read_bytes()).hexdigest() for path in source.iterdir()}


def cache_for(tmp_path, source, settings):
    return AnalysisCheckpointStore(
        tmp_path / "private" / "checkpoints.db", source, None, settings, "review-fixture",
    )


def legacy_unversioned_key(source, settings):
    # Fixture for the previously shipped context format, deliberately independent
    # of the current cache's algorithm declarations.
    def encoded(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                          separators=(",", ":")).encode()

    roots = [os.path.normcase(str(source.resolve())), None]
    root_key = sha256(encoded(roots)).hexdigest()
    values = asdict(settings)
    for name in ("destination_root", "output_keep_template", "output_reject_template",
                 "transfer_mode", "learn_preferences"):
        values.pop(name, None)
    return sha256(encoded({
        "schema": "cm12-metrics-v1", "app_version": __version__, "roots": root_key,
        "settings": values, "provider": "review-fixture",
    })).hexdigest()


def test_pre_algorithm_version_namespace_cannot_reuse_ambiguous_metrics(tmp_path):
    source = fixture_source(tmp_path)
    before = hashes(source)
    settings = CullingSettings()
    legacy_key = legacy_unversioned_key(source, settings)
    with cache_for(tmp_path, source, settings) as cache:
        first = engine.analyze_folder(
            source, face_analyzer=ReviewProvider(), checkpoint_store=cache,
        )
        # Even a valid-looking 256-bit payload lacks algorithm provenance under
        # this old namespace and must not be silently treated as current metrics.
        cache.connection.execute("UPDATE analysis_checkpoints SET analysis_key=?", (legacy_key,))
        cache.connection.execute("UPDATE checkpoint_contexts SET analysis_key=?", (legacy_key,))
    retry = ReviewProvider()
    with cache_for(tmp_path, source, settings) as cache:
        restored = engine.analyze_folder(
            source, face_analyzer=retry, checkpoint_store=cache, resume_cached=True,
        )
        assert retry.calls == 3
        assert cache.key != legacy_key
        assert cache.connection.execute(
            "SELECT count(*) FROM analysis_checkpoints WHERE analysis_key=?", (legacy_key,),
        ).fetchone()[0] == 0
    assert {r.asset.asset_id for r in restored} == {r.asset.asset_id for r in first}
    assert all(len(r.phash) == 32 for r in restored)
    assert hashes(source) == before


def test_checksum_valid_legacy_64bit_hash_recomputes_only_the_invalid_asset(tmp_path):
    source = fixture_source(tmp_path)
    before = hashes(source)
    settings = CullingSettings()
    with cache_for(tmp_path, source, settings) as cache:
        first = engine.analyze_folder(
            source, face_analyzer=ReviewProvider(), checkpoint_store=cache,
        )
        target = first[0].asset.asset_id
        row = cache.connection.execute(
            "SELECT payload_json FROM analysis_checkpoints WHERE asset_id=?", (target,),
        ).fetchone()
        payload = json.loads(row[0])
        payload["phash"] = "ab" * 8
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"))
        cache.connection.execute(
            "UPDATE analysis_checkpoints SET payload_json=?,payload_sha256=? WHERE asset_id=?",
            (encoded, sha256(encoded.encode()).hexdigest(), target),
        )
    retry = ReviewProvider()
    with cache_for(tmp_path, source, settings) as cache:
        assert cache.get(target) is None
        assert cache.get(first[1].asset.asset_id) is not None
        restored = engine.analyze_folder(
            source, face_analyzer=retry, checkpoint_store=cache, resume_cached=True,
        )
        assert retry.calls == 1
        repaired = cache.get(target)
        assert repaired is not None and len(repaired.phash) == 32
        assert repaired.phash != bytes.fromhex("ab" * 8)
    assert len(restored) == 3 and all(len(r.phash) == 32 for r in restored)
    assert hashes(source) == before
