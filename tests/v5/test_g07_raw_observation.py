from collections import Counter
from copy import deepcopy
from dataclasses import replace
import json
import os

from PIL import Image
import pytest

from otis_culling.core import CullingSettings, PhotoAsset
from otis_culling.engine import analyze_asset
from otis_culling.sources.fingerprints import capture_source_fingerprints


@pytest.fixture
def observation_inputs(tmp_path, monkeypatch):
    path = tmp_path / "original.jpg"
    Image.new("RGB", (168, 144), (70, 110, 150)).save(path)
    sidecar = path.with_suffix(".xmp")
    sidecar.write_text("original", encoding="utf-8")
    asset = PhotoAsset("old", path, tmp_path, path.name, companions=(sidecar,))
    box = [.22, .25, .54, .48]
    calls = Counter()

    class FaceProvider:
        review_only = True

        def analyze(self, rgb):
            calls["face"] += 1
            return {
                "schema_version": "face-observations-v1", "face_count": 1,
                "face_regions": [box], "eye_status": "OPEN",
                "face_observations": [{
                    "face_id": "face-0", "face_region": box, "validity": "VALID",
                    "face_width_px": 91, "left_ear": .22, "right_ear": .24,
                    "left_blink_score": .11, "right_blink_score": .12,
                    "normalized_face_blur": .09, "eye_status": "OPEN",
                    "visibility_measured": {"left_eye": "CLEAR", "right_eye": "CLEAR"},
                    "visibility": {"left_eye": "CLEAR", "right_eye": "CLEAR"},
                    "significance": "SUBJECT", "eye_gaze_measured": "CAMERA",
                }],
            }

    def measure_variant(record, rgb, *, should_cancel=None):
        from otis_culling.models.variant_landmarks import _summary

        calls["variant"] += 1
        record.quality_evidence["variant_observation"] = {
            "version": 1, "status": "MEASURED", "people": [],
            "size": [rgb.shape[1], rgb.shape[0]], "frame": _summary(rgb),
        }

    monkeypatch.setattr("otis_culling.models.variant_landmarks.measure_variants", measure_variant)
    return asset, FaceProvider(), calls


@pytest.fixture
def measured(observation_inputs):
    asset, provider, _ = observation_inputs
    return analyze_asset(asset, CullingSettings(workflow_version=3), face_analyzer=provider)


def test_raw_observation_remaps_verified_family_and_drops_derived_state(measured, tmp_path):
    from otis_culling.storage.raw_observation import encode_raw_observation, restore_raw_observation

    measured.decision.set_manual(False)
    measured.decision.group_id = "old-group"
    measured.decision.machine_rank = 3
    measured.quality_evidence.update(policy_result={}, burst_v3={}, merge_state={}, subject_policy={})
    measured.quality_evidence["global_blur"].update(status="SUSPECTED", issue_code="BLUR")
    face = measured.face_evidence["face_observations"][0]
    face.update(track_id="old-track", manual_obstruction="LEFT_HAIR", significance="PINNED")
    face["visibility"]["left_eye"] = "UNCERTAIN"

    payload = json.loads(json.dumps(encode_raw_observation(measured), allow_nan=False))
    saved = json.dumps(payload)
    for key in ("policy_result", "burst_v3", "merge_state", "subject_policy", "track_id",
                "manual_obstruction", "significance", "eye_status", "old-group", "issue_code"):
        assert key not in saved

    new_path = tmp_path / "renamed.jpg"
    new_path.write_bytes(measured.asset.path.read_bytes())
    new_sidecar = new_path.with_suffix(".xmp")
    new_sidecar.write_bytes(measured.asset.companions[0].read_bytes())
    fresh_asset = replace(measured.asset, asset_id="fresh", path=new_path, relative_path=new_path.name,
                          companions=(new_sidecar,), captured_at=1234)
    fingerprints = capture_source_fingerprints((new_path, new_sidecar))
    restored = restore_raw_observation(payload, fresh_asset, fingerprints)
    assert restored.asset == fresh_asset
    assert restored.source_fingerprints == fingerprints
    assert restored.decision.asset_id == "fresh" and restored.decision.override is None
    assert restored.decision.group_id is None and restored.decision.machine_rank is None
    assert restored.decision.issues == set()
    assert restored.phash == measured.phash and restored.color_signature == measured.color_signature
    assert restored.face_count == measured.face_count and restored.eye_status == "UNKNOWN"
    restored_face = restored.face_evidence["face_observations"][0]
    assert restored_face["visibility"]["left_eye"] == "CLEAR"
    assert restored_face["left_blink_score"] == face["left_blink_score"]
    assert restored.quality_evidence["subject_quality_raw_v5"]["regions"]["face-0"]["exposure"] == (
        measured.quality_evidence["subject_quality_raw_v5"]["regions"]["face-0"]["exposure"]
    )
    assert restore_raw_observation(payload, fresh_asset, {str(new_path): fingerprints[str(new_path)]}) is None
    new_sidecar.write_text("modified", encoding="utf-8")
    assert restore_raw_observation(payload, fresh_asset,
                                   capture_source_fingerprints((new_path, new_sidecar))) is None


def test_raw_codec_missing_or_failed_measurements_are_cache_misses(measured):
    from otis_culling.storage.raw_observation import encode_raw_observation, restore_raw_observation

    payload = encode_raw_observation(measured)
    incomplete = deepcopy(payload)
    del incomplete["quality"]["subject_quality_raw_v5"]["regions"]["face-0"]
    assert restore_raw_observation(incomplete, measured.asset, measured.source_fingerprints) is None
    stale = deepcopy(payload)
    stale["face"]["face_observations"][0]["manual_obstruction"] = "LEFT_HAIR"
    assert restore_raw_observation(stale, measured.asset, measured.source_fingerprints) is None
    stale = deepcopy(payload)
    stale["quality"]["subject_quality_raw_v5"]["regions"]["face-0"]["occlusion"]["manual_obstruction"] = "LEFT_HAIR"
    assert restore_raw_observation(stale, measured.asset, measured.source_fingerprints) is None
    measured.diagnostics.append("BODY_EDGE_MASK_FAILED:INFERENCE_ERROR")
    assert encode_raw_observation(measured) is None


def test_rebuild_standard_cautious_decisions_from_raw(measured, monkeypatch):
    from otis_culling.domain.evidence_v5 import validate_observation
    from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
    from otis_culling.storage.raw_observation import encode_raw_observation, restore_raw_observation
    from otis_culling.workflows.reclassify import CachedReclassifier

    recovered = restore_raw_observation(
        encode_raw_observation(measured), measured.asset, measured.source_fingerprints,
    )
    recovered.quality_evidence["raw_evidence_v5"] = validate_observation(recovered)

    def unexpected_inference(*args, **kwargs):
        pytest.fail("Rebuilding a raw observation called the landmark model")

    monkeypatch.setattr("otis_culling.models.variant_landmarks.measure_variants", unexpected_inference)
    for mode in ("standard", "cautious"):
        settings = snapshot_settings(CullingSettings(workflow_version=3), factory_snapshot(mode))
        [expected] = CachedReclassifier().reclassify([measured], settings)
        [actual] = CachedReclassifier().reclassify([recovered], settings)
        assert actual.decision == expected.decision
        assert actual.eye_status == expected.eye_status
        for field in ("policy_result", "subject_context", "edge_intruder", "burst_v3"):
            assert actual.quality_evidence.get(field) == expected.quality_evidence.get(field)


def test_store_rejects_changed_family_and_never_publishes_failed_record(measured, tmp_path):
    from hashlib import sha256
    from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore

    db = tmp_path.parent / f"{tmp_path.name}-cache" / "checkpoint.db"
    key = sha256(b"test-measurement-identity").hexdigest()
    old = measured.source_fingerprints
    with AnalysisCheckpointStore(db, tmp_path, None, CullingSettings(workflow_version=3), "test") as store:
        assert store.put_observation(key, measured)
        assert store.get_observation(key, measured.asset, old).asset == measured.asset
        measured.status = "UNREADABLE"
        assert not store.put_observation(key, measured)
        assert store.get_observation(key, measured.asset, old).status == "OK"
        sidecar = measured.asset.companions[0]
        sidecar.write_bytes(b"modified")
        current = capture_source_fingerprints((measured.asset.path, sidecar))
        assert store.get_observation(key, measured.asset, current) is None


def test_worker_stages_raw_records_until_model_identity_is_confirmed(measured, tmp_path):
    from hashlib import sha256
    from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore

    db = tmp_path.parent / f"{tmp_path.name}-cache" / "checkpoint.db"
    settings = CullingSettings(workflow_version=3)
    key = sha256(b"model identity pending postflight").hexdigest()
    old = measured.source_fingerprints

    with AnalysisCheckpointStore(db, tmp_path, None, settings, "test", defer_observations=True) as worker:
        assert worker.put_observation(key, measured)
        assert worker.get_observation(key, measured.asset, old) is None
        with AnalysisCheckpointStore(db, tmp_path, None, settings, "test") as other:
            assert other.get_observation(key, measured.asset, old) is None
        assert not worker.publish_observations(should_cancel=lambda: True)
    with AnalysisCheckpointStore(db, tmp_path, None, settings, "test") as other:
        assert other.get_observation(key, measured.asset, old) is None
    with AnalysisCheckpointStore(db, tmp_path, None, settings, "test", defer_observations=True) as worker:
        assert worker.put_observation(key, measured)
        assert worker.publish_observations()
    with AnalysisCheckpointStore(db, tmp_path, None, settings, "test") as other:
        assert other.get_observation(key, measured.asset, old).asset == measured.asset


def test_private_staging_does_not_reserve_the_shared_database_writer(measured, tmp_path):
    from hashlib import sha256
    from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore

    db = tmp_path.parent / f"{tmp_path.name}-cache" / "checkpoint.db"
    settings = CullingSettings(workflow_version=3)
    key = sha256(b"private staging lock scope").hexdigest()
    with (AnalysisCheckpointStore(db, tmp_path, None, settings, "test", defer_observations=True) as worker,
          AnalysisCheckpointStore(db, tmp_path, None, settings, "test") as other):
        other.connection.execute("PRAGMA busy_timeout=0")
        checks = 0

        def check_while_staged():
            nonlocal checks
            checks += 1
            if checks == 3:
                other.put(measured)
            return False

        assert worker.put_observation(key, measured, should_cancel=check_while_staged)
        assert checks == 3 and other.get(measured.asset.asset_id) is not None


def test_exact_retry_checkpoint_misses_when_raw_measurement_identity_changes(measured, tmp_path):
    from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore

    db = tmp_path.parent / f"{tmp_path.name}-cache" / "checkpoint.db"
    settings = CullingSettings(workflow_version=3)
    with AnalysisCheckpointStore(db, tmp_path, None, settings, "test",
                                 measurement_signature=TEST_SIGNATURE) as first:
        first.put(measured)
        assert first.get(measured.asset.asset_id) is not None
    changed = {**TEST_SIGNATURE, "preprocess": {"face": "test-v2"}}
    with AnalysisCheckpointStore(db, tmp_path, None, settings, "test",
                                 measurement_signature=changed) as current:
        assert current.get(measured.asset.asset_id) is None


TEST_SIGNATURE = dict(raw_schema=1, provider="test-CPU", models={"face": "a" * 64},
                      preprocess={"face": "test-v1"}, settings={})


def test_normal_folder_scan_reuses_measurement_and_force_cold_bypasses_it(observation_inputs, tmp_path):
    from otis_culling.engine import analyze_folder
    from otis_culling.otis_profiles import factory_snapshot, snapshot_settings
    from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore

    asset, provider, calls = observation_inputs
    standard = snapshot_settings(CullingSettings(workflow_version=3), factory_snapshot("standard"))
    cautious = snapshot_settings(CullingSettings(workflow_version=3), factory_snapshot("cautious"))
    cache = tmp_path.parent / f"{tmp_path.name}-cache" / "checkpoint.db"

    def scan(config, source, *, cold=False, signature=TEST_SIGNATURE):
        with AnalysisCheckpointStore(cache, tmp_path, None, config, "test",
                                     measurement_signature=signature) as store:
            [row] = analyze_folder(tmp_path, config, face_analyzer=provider, assets_override=[source],
                                   checkpoint_store=store, force_cold=cold, resume_cached=cold)
            return row

    original = scan(standard, asset, cold=True)
    assert calls == {"face": 1, "variant": 1}
    warm = scan(standard, asset)
    assert calls == {"face": 1, "variant": 1}
    assert warm.decision == original.decision and warm.thumbnail_png == original.thumbnail_png
    for field in ("policy_result", "subject_context", "edge_regions", "burst_v3", "quota_report"):
        assert warm.quality_evidence.get(field) == original.quality_evidence.get(field)

    relocated = tmp_path / "relocated.jpg"
    companion = relocated.with_suffix(".xmp")
    relocated.write_bytes(asset.path.read_bytes())
    companion.write_bytes(asset.companions[0].read_bytes())
    fresh = replace(asset, asset_id="new", path=relocated, relative_path=relocated.name,
                    companions=(companion,), captured_at=123.)
    reused = scan(cautious, fresh)
    assert calls == {"face": 1, "variant": 1}
    assert reused.decision.asset_id == "new" and reused.asset.captured_at == 123.
    assert set(reused.source_fingerprints) == {str(relocated), str(companion)}

    old_stat = companion.stat()
    companion.write_bytes(b"modified")  # Same size and same mtime as the saved companion.
    os.utime(companion, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    scan(cautious, fresh)
    assert calls == {"face": 2, "variant": 2}
    scan(cautious, fresh, signature={**TEST_SIGNATURE, "models": {"face": "b" * 64}})
    assert calls == {"face": 3, "variant": 3}
    scan(cautious, fresh, cold=True)
    assert calls == {"face": 4, "variant": 4}


def test_stream_warm_waits_for_complete_family_and_reads_one_raw_row(observation_inputs, tmp_path, monkeypatch):
    from otis_culling.storage.analysis_checkpoints import AnalysisCheckpointStore
    from otis_culling.workflows.stream_analysis import analyze_stream, source_roots

    asset, provider, calls = observation_inputs
    companion = asset.companions[0]
    companion.unlink()
    roots = source_roots(tmp_path, None, "JPG_PLUS_RAW")
    settings = CullingSettings(workflow_version=3)
    cache = tmp_path.parent / f"{tmp_path.name}-cache" / "checkpoint.db"
    with AnalysisCheckpointStore(cache, tmp_path, None, settings, "test",
                                 measurement_signature=TEST_SIGNATURE) as store:
        [old] = analyze_stream(roots, settings, checkpoint_store=store, face_analyzer=provider)
        assert old.asset.companions == () and calls["face"] == 1
        companion.write_bytes(b"new companion")
        # The first batch is just the JPEG. A normal streaming hit for that
        # provisional family must be superseded when the XMP is discovered.
        [changed] = analyze_stream(roots, settings, checkpoint_store=store, face_analyzer=provider)
        assert changed.asset.companions == (companion,) and calls["face"] == 2
        lookups = []
        get = store.get_observation

        def observed(key, current, fingerprints):
            lookups.append(current.companions)
            return get(key, current, fingerprints)

        monkeypatch.setattr(store, "get_observation", observed)
        [warm] = analyze_stream(roots, settings, checkpoint_store=store, face_analyzer=provider,
                                resume_cached=True)
        assert lookups == [(companion,)] and calls == {"face": 2, "variant": 2}
        assert warm.source_fingerprints == changed.source_fingerprints
        assert warm.decision == changed.decision
