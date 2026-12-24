"""Read-only image analysis and deterministic source-inspired grouping.

This first runnable stage deliberately does not claim the original model's
eyes/face quality accuracy. It reports missing model evidence explicitly.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict, replace
from pathlib import Path
from hashlib import sha1
from io import BytesIO
from typing import Callable, Sequence
from copy import deepcopy
import json
import sqlite3
import numpy as np
from PIL import Image

from .core import CullingSettings, PhotoAsset, PhotoDecision, keep_quota, update_face_check_issue
from .sources.fingerprints import capture_source_fingerprints, FingerprintCancelled
from .sources.exif import upright_size
from .media.thumbnail_service import ThumbnailService
from .analysis import RAW_EXTENSIONS, scan_folder, load_rgb, compute_phash256, grayscale_900, hamming_distance256, global_sharpness, UnsupportedRawPreview


@dataclass
class PhotoAnalysis:
    asset: PhotoAsset
    decision: PhotoDecision
    thumbnail_png: bytes = b""
    sharpness: float | None = None
    phash: bytes | None = None
    color_signature: tuple[float, ...] | None = None
    status: str = "OK"
    eye_status: str = "UNAVAILABLE"
    face_count: int = 0
    face_regions: list[tuple[float, float, float, float]] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)
    source_fingerprints: dict[str, dict] = field(default_factory=dict)
    face_evidence: dict = field(default_factory=dict)
    quality_evidence: dict = field(default_factory=dict)
    workflow_version: int | None = None


def _make_thumbnail(rgb: np.ndarray, max_side: int = 450) -> bytes:
    image = Image.fromarray(rgb, "RGB")
    if max(image.size) > max_side:
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    stream = BytesIO()
    # Fast compression: decoded pixels are identical to optimize=True;
    # Level 2 stays within the Windows size bound on textured inputs.
    image.save(stream, format="PNG", compress_level=2)
    return stream.getvalue()


def glare_fraction(rgb: np.ndarray) -> float:
    """Share of pixels that are nearly pure white (HSV V >= 250 and S <= 30)."""
    import cv2
    hsv = cv2.cvtColor(np.ascontiguousarray(rgb, dtype=np.uint8), cv2.COLOR_RGB2HSV)
    return round(float(np.mean((hsv[..., 2] >= 250) & (hsv[..., 1] <= 30))), 5)


def _signature(rgb: np.ndarray) -> tuple[float, ...]:
    # Keep the existing float32 pixel order, including its rounding on large
    # frames. Alternative integer sums or float64 moments change saved evidence.
    pixels = np.array(rgb, dtype=np.float32)
    if pixels.flags.c_contiguous:
        count = pixels.shape[0] * pixels.shape[1]
        means = np.einsum("hwc->c", pixels) / count
        pixels -= means
        np.square(pixels, out=pixels)
        stds = np.sqrt(np.einsum("hwc->c", pixels) / count)
    else:
        # A third-party decoder may supply planar channels. NumPy's original
        # reduction order for that layout differs from interleaved RGB.
        means = pixels.mean(axis=(0, 1))
        stds = pixels.std(axis=(0, 1), mean=means[None, None, :])
    return tuple(float(x) for x in np.concatenate((means, stds)))


def _analyzed_asset(asset: PhotoAsset, frame_width: int, frame_height: int) -> PhotoAsset:
    # A source can change between folder preview and analysis. Read the
    # current header in the worker; keep the model's resized tensor separate.
    if asset.media_type != "RAW" and asset.path.suffix.lower() not in RAW_EXTENSIONS:
        try:
            with Image.open(asset.path) as image:
                width, height = upright_size(*image.size, image.getexif().get(274))
            return replace(asset, width=width, height=height, source_dimensions_known=True)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            pass
    return replace(asset, width=frame_width, height=frame_height, source_dimensions_known=False)


def _refresh_source_metadata(asset, fingerprints, frame_size, workflow_version, *, selector_version=1):
    measured = _analyzed_asset(asset, *frame_size)
    if workflow_version < 3 or asset.timestamp_confidence == "PROVIDED":
        return measured
    timestamp = fingerprints[str(asset.path)]["mtime_ns"] / 1_000_000_000
    if asset.media_type == "RAW":
        if selector_version==4:
            from .sources.exif import inspect_raw_capture
            from .diagnostics import timing
            header=inspect_raw_capture(asset.path,timestamp)
            if header is not None:
                from .sources.exif import upright_size
                if header.width > 0 and header.height > 0:
                    width,height=upright_size(header.width,header.height,header.orientation)
                    measured=replace(measured,width=width,height=height,source_dimensions_known=True)
                timing.mark("RAW_METADATA_OK", source_dimensions_known=measured.source_dimensions_known,
                            source_width=measured.width,source_height=measured.height,
                            frame_width=frame_size[0],frame_height=frame_size[1],
                            clock_kind=header.capture_clock.get("kind") if header.capture_clock else None)
                return replace(measured,captured_at=header.captured_at_utc.timestamp(),
                               timestamp_confidence=header.timestamp_confidence,capture_clock=header.capture_clock)
            timing.mark("RAW_METADATA_BLOCKED",reason="HEADER_CLOCK_UNAVAILABLE")
        return replace(measured, captured_at=timestamp, capture_clock=None)
    from .sources.exif import inspect_jpeg

    header = inspect_jpeg(asset.path, timestamp)
    return replace(measured, is_readable=True, captured_at=header.captured_at_utc.timestamp(),
                   timestamp_confidence=header.timestamp_confidence, capture_clock=header.capture_clock)


def _apply_frame_warnings(record, settings):
    from .media.motion_blur import is_motion_blur
    from .media.pose_warning import classify_tilt

    quality = record.quality_evidence
    if settings.blur_sensitivity and is_motion_blur(quality.get("motion_blur")):
        record.decision.issues.add("MOTION_BLUR")
    tilt = classify_tilt(quality["frame_tilt"]["measured_degrees"], enabled=settings.tilt_enabled,
                         threshold_deg=settings.intentional_tilt_deg)
    for code, diagnostic in (
        (tilt.issue_code, "FRAME_TILT_REVIEW_ONLY"),
        (quality["exposure"]["warning_code"], "EXPOSURE_WARNING_ONLY"),
        ((quality["global_blur"] or {}).get("issue_code"), "GLOBAL_BLUR_REVIEW_ONLY"),
    ):
        if code:
            record.decision.issues.add(code)
            record.diagnostics.append(diagnostic)


def _rebuild_raw_classification(record, settings):
    from .media.global_blur import GlobalBlurObservation, classify_global_blur
    from .media.quality_metrics import FaceBlurObservation, classify_face_blur
    from .models.face_observations import classify_face_observations

    quality = record.quality_evidence
    exposure = quality["exposure"]
    exposure.update(warning_code="DARK_IMAGE" if settings.dark_warning_enabled and
                    exposure["low_luma_fraction"] >= .85 else None, auto_reject=False)
    quality["global_blur"] = asdict(classify_global_blur(
        GlobalBlurObservation(**quality["global_blur"]), settings.blur_sensitivity))
    quality["subject_quality_raw_v5"]["object_quality"]["focus"] = deepcopy(quality["global_blur"])
    _apply_frame_warnings(record, settings)

    faces = record.face_evidence["face_observations"]
    for face in faces:
        face["significance"] = "SUBJECT"
        if "eye_gaze_measured" in face and any(
            face["visibility"].get(side) != "CLEAR" for side in ("left_eye", "right_eye")
        ):
            face["eye_gaze"] = "UNKNOWN"
    classified = classify_face_observations(faces, settings)
    record.face_evidence.update(classified)
    record.eye_status = classified["eye_status"]
    record.decision.issues.update(classified["issues"])
    quality["face_blur"] = asdict(classify_face_blur([
        FaceBlurObservation(face["face_id"], face.get("normalized_face_blur")) for face in faces
    ], settings.blur_sensitivity))
    if record.decision.issues.intersection({"BLUR", "EYES_CLOSED"}):
        if record.face_evidence.get("review_only"):
            record.diagnostics.append("MODEL_REVIEW_ONLY_NO_AUTO_REJECT")
        else:
            record.decision.auto_keep = False


def _same_burst(a: PhotoAnalysis, b: PhotoAnalysis, max_seconds: int = 10) -> bool:
    if a.phash is None or b.phash is None or a.color_signature is None or b.color_signature is None:
        return False
    if a.asset.captured_at > 0 and b.asset.captured_at > 0:
        if abs(a.asset.captured_at - b.asset.captured_at) > max_seconds:
            return False
    if hamming_distance256(a.phash, b.phash) > 48:
        return False
    # Explicit reconstruction fallback: reject stark color/exposure changes
    # even when the low-frequency image hashes happen to be close.
    signatures = np.asarray(a.color_signature) - np.asarray(b.color_signature)
    if float(np.linalg.norm(signatures)) > 80.0:
        return False
    return True


def apply_duplicate_groups(analyses: list[PhotoAnalysis], settings: CullingSettings, *, provisional=False) -> None:
    """CM09 versioned complete-link grouping; manual overrides remain authoritative."""
    from .culling.groups import DuplicateService
    DuplicateService().apply_groups(analyses, settings, provisional=provisional)


def analyze_asset(asset, opts, *, face_analyzer=None, should_cancel=None, checkpoint_store=None,
                  resume_cached=False, prior=None, force_cold=False, raw_reused=None, publish_raw=True,
                  on_sample=None, active_time=None, prepared=None, strategy=None,
                  verified_fingerprints=None):
    """Score one logical asset. Late sidecars only require new member fingerprints.

    ``verified_fingerprints`` is a run-local token: full SHA-256 family
    fingerprints for a first cold read only. Reuse of a previous row,
    checkpoints and the final stream pass always require a fresh capture.
    This optional hint never replaces post-read verification.
    """
    from .storage.analysis_checkpoints import retryable_analysis
    from time import perf_counter
    stage_start = perf_counter()
    selector_version=(opts.decision_policy or {}).get("delivery_selector_version",1)
    if on_sample is not None:
        from time import monotonic
        active_time = active_time or monotonic
        started = active_time()
    origin = "UNKNOWN"
    thumbnails = ThumbnailService() if opts.workflow_version >= 3 else None
    record = PhotoAnalysis(asset=asset, decision=PhotoDecision(asset_id=asset.asset_id))
    # Cached and failed reads have no fresh pixel measurements. Preserve raw ROI evidence on replay.
    rgb = None
    observation_key = None
    publish_measured = False
    canonical_thumbnail_verified = False
    frame_lease = None
    family = (asset.path, *asset.companions)
    from .diagnostics import timing
    def measured(stage,fn,*args,**kwargs):
        if timing.current_shoot_trace() is not None or timing.capture_enabled():
            return timing.measure_call(stage,fn,*args,**kwargs)
        return fn(*args,**kwargs)

    def save_thumbnail(primary, *, direct=False):
        if thumbnails is None or (should_cancel is not None and should_cancel()):
            return
        try:
            thumbnails.save_analysis(asset, primary, record.thumbnail_png, direct=direct)
        except (OSError, ValueError):
            # Preview cache availability is independent of analysis decisions.
            pass

    try:
        if (verified_fingerprints is not None and prior is None and force_cold
                and checkpoint_store is None and not resume_cached
                and set(verified_fingerprints) == {str(member) for member in family}):
            record.source_fingerprints = verified_fingerprints
        else:
            purpose = "final" if prior is not None and publish_raw else "pre"
            record.source_fingerprints = measured("ASSET_SOURCE_HASH", capture_source_fingerprints,
                                                  family, should_cancel=should_cancel, purpose=purpose)
        fingerprints = record.source_fingerprints
        primary = fingerprints[str(asset.path)]
        from_raw = raw_reused is not None and asset.asset_id in raw_reused
        cached = prior
        if cached is not None and from_raw and cached.source_fingerprints != fingerprints:
            cached = None
        if checkpoint_store is not None:
            key_for = getattr(checkpoint_store, "observation_key_for", None)
            if key_for is not None:
                observation_key = key_for(asset, fingerprints, opts)
        prior_matches = (cached is not None and cached.status == "OK" and cached.asset.path == asset.path
                         and cached.source_fingerprints.get(str(asset.path)) == fingerprints[str(asset.path)])
        raw = None
        if observation_key is not None and not force_cold and not prior_matches:
            try:
                raw = checkpoint_store.get_observation(observation_key, asset, fingerprints)
                timing.mark("RAW_OBSERVATION_LOOKUP", hit=raw is not None)
                timing.perf_count("cache_lookup", namespace="raw_observation",
                                  result="hit" if raw is not None else "miss")
            except sqlite3.Error as exc:
                timing.mark("RAW_OBSERVATION_LOOKUP", hit=False, error=type(exc).__name__)
        if (raw is None and observation_key is None and cached is None
                and resume_cached and not force_cold and checkpoint_store and not from_raw):
            cached = checkpoint_store.get(asset.asset_id)
        if raw is not None:
            origin = "CACHE"
            record = raw
            frame_size = record.quality_evidence["variant_observation"]["size"]
            record.asset = _refresh_source_metadata(asset, fingerprints, frame_size, opts.workflow_version,selector_version=selector_version)
            # Use the cold thumbnail pixel path so later embeddings are comparable.
            cached_png = thumbnails.get_analysis(asset, primary) if thumbnails is not None else None
            record.thumbnail_png = cached_png or _make_thumbnail(load_rgb(asset.path))
            if capture_source_fingerprints(family, should_cancel, purpose="cache_restore") != fingerprints:
                raise OSError("SOURCE_CHANGED_DURING_ANALYSIS")
            canonical_thumbnail_verified = True
            if cached_png is None:
                save_thumbnail(primary)
            _rebuild_raw_classification(record, opts)
            if raw_reused is not None:
                raw_reused.add(asset.asset_id)
        elif (cached is not None and cached.status == "OK"
                and (prior is not None or not retryable_analysis(cached))
                and cached.asset.path == asset.path
                and (cached is prior or observation_key is None or cached.source_fingerprints == fingerprints)
                and (cached.source_fingerprints.get(str(asset.path)) == record.source_fingerprints[str(asset.path)]
                     if opts.workflow_version >= 3 else
                     cached.source_fingerprints == record.source_fingerprints
                     and cached.asset.companions == asset.companions)):
            if from_raw or cached is not prior:
                origin = "CACHE"
            fingerprints = record.source_fingerprints
            record = deepcopy(cached)
            record.source_fingerprints = fingerprints
            if thumbnails is not None and not record.thumbnail_png:
                record.thumbnail_png = thumbnails.get_analysis(asset, primary, direct=True)
                if record.thumbnail_png is None:
                    record.thumbnail_png = _make_thumbnail(load_rgb(asset.path, max_side=450))
                    # The prior path historically resized directly to 450. Its
                    # blob must never replace a thumbnail made from the 1600px frame.
                    try:
                        unchanged = capture_source_fingerprints((asset.path,), should_cancel, purpose="thumbnail")
                    except OSError:
                        unchanged = {}
                    if unchanged.get(str(asset.path)) == primary:
                        save_thumbnail(primary, direct=True)
            if opts.workflow_version >= 3 and asset.timestamp_confidence != "PROVIDED":
                asset = replace(asset, captured_at=cached.asset.captured_at,
                                timestamp_confidence=cached.asset.timestamp_confidence,
                                is_readable=cached.asset.is_readable)
            if cached.asset.source_dimensions_known:
                record.asset = replace(asset, width=cached.asset.width, height=cached.asset.height,
                                       source_dimensions_known=True)
            else:
                record.asset = _analyzed_asset(asset, cached.asset.width, cached.asset.height)
            if selector_version==4 and asset.media_type=="RAW":
                record.asset=_refresh_source_metadata(record.asset,fingerprints,(record.asset.width,record.asset.height),
                                                     opts.workflow_version,selector_version=4)
            publish_measured = cached is prior and not from_raw
        else:
            origin = "INFERENCE"
            if raw_reused is not None:
                raw_reused.discard(asset.asset_id)
            if prepared is not None:
                from .workflows.adaptive_prefetch import PreparedInput
            if (prepared is not None and isinstance(prepared, PreparedInput) and prepared.asset_id == asset.asset_id
                    and prepared.family_fingerprints == fingerprints):
                rgb = prepared.preview_RGB
                timing.mark("R3_PREFETCH_CONSUME", asset_id=asset.asset_id, hit=True)
            else:
                rgb = measured("ASSET_DECODE",load_rgb,asset.path)
                if prepared is not None:
                    timing.mark("R3_PREFETCH_CONSUME", asset_id=asset.asset_id, hit=False,
                                reason="FAMILY_MISMATCH")
            if strategy is not None and strategy.auto:
                from .media.analysis_frame_v3 import FrameLease
                from .sources.raw_header import raw_dimensions
                raw_lease=(selector_version==4 and strategy.compatible_media and asset.media_type=="RAW"
                           and raw_dimensions(asset.path) is not None)
                raster_lease=(asset.path.suffix.lower() in {".jpg",".jpeg"} or
                              (selector_version==4 and strategy.compatible_media and asset.media_type!="RAW"))
                if raw_lease or raster_lease:
                    from .analysis import load_raw_sensor_rgb
                    frame_lease = FrameLease((asset.path, fingerprints[str(asset.path)]),rgb,
                                             load_raw_sensor_rgb if raw_lease else load_rgb,
                                             should_cancel=should_cancel,compatible=selector_version==4 and strategy.compatible_media,
                                             raw=raw_lease,gate=getattr(strategy,"full_res_gate",None),
                                             budget=getattr(strategy,"frame_budget",None))
            record.asset = _refresh_source_metadata(asset, fingerprints, (rgb.shape[1], rgb.shape[0]),
                                                    opts.workflow_version,selector_version=selector_version)
            gray900 = grayscale_900(rgb)   # PR-04: one shared derived view
            record.phash = compute_phash256(rgb, gray=gray900)
            record.sharpness = global_sharpness(rgb, gray=gray900)
            record.thumbnail_png = measured("ASSET_THUMBNAIL",_make_thumbnail,rgb)
            record.color_signature = _signature(rgb)
            # Darkness is diagnostic only; absence of face evidence is UNKNOWN.
            from .media.quality_metrics import QualityMetricsService
            metrics = measured("ASSET_QUALITY",QualityMetricsService().analyze,
                rgb, faces=[], blur_sensitivity=opts.blur_sensitivity,
                dark_warning_enabled=opts.dark_warning_enabled,
                capture_histogram=bool(opts.workflow_version == 3 and opts.decision_policy),
            )
            record.quality_evidence = json.loads(json.dumps(asdict(metrics), allow_nan=False))
            if opts.workflow_version >= 3:
                record.quality_evidence["glare_fraction"] = glare_fraction(rgb)
                from .media.motion_blur import measure_motion_blur
                record.quality_evidence["motion_blur"] = measure_motion_blur(rgb)
            _apply_frame_warnings(record, opts)
            # Eye model is never silently assumed available. A future licensed
            # adapter may provide measured per-face signals and scores here.
            if face_analyzer is not None:
                try:
                    if getattr(face_analyzer, "model_diagnostic", None):
                        record.diagnostics.append(
                            face_analyzer.model_diagnostic
                        )
                    face_start = perf_counter()
                    details = face_analyzer.analyze(rgb)
                    timing.mark("FACE_STACK", elapsed_ms=round((perf_counter()-face_start)*1000,3),
                                provider=details.get("model_provider","UNKNOWN"))
                    if opts.workflow_version >= 3:
                        from .models.face_detail import refine_face_detail
                        detail_start = perf_counter()
                        if frame_lease is None:
                            refine_face_detail(details, asset.path, rgb, face_analyzer, opts, should_cancel)
                        else:
                            refine_face_detail(details, asset.path, rgb, face_analyzer, opts, should_cancel,
                                               frame_lease=frame_lease)
                        timing.mark("FACE_DETAIL", elapsed_ms=round((perf_counter()-detail_start)*1000,3))
                    record.face_evidence = json.loads(json.dumps(details, allow_nan=False))
                    if opts.workflow_version >= 3:
                        from .media.quality_metrics import FaceBlurObservation, classify_face_blur
                        faces = record.face_evidence.get("face_observations", [])
                        record.quality_evidence["face_blur"] = asdict(classify_face_blur(
                            [FaceBlurObservation(str(f.get("face_id", i)), f.get("normalized_face_blur"))
                             for i, f in enumerate(faces)], opts.blur_sensitivity))
                    record.face_evidence["review_only"] = bool(
                        getattr(face_analyzer, "review_only", False)
                    )
                    record.eye_status = str(details.get("eye_status", "UNKNOWN"))
                    record.face_count = int(details.get("face_count", 0))
                    record.face_regions = list(details.get("face_regions", []))
                    record.diagnostics.extend(details.get("diagnostics", []))
                    for issue in details.get("issues", []):
                        if issue not in record.decision.issues:
                            record.decision.issues.add(issue)
                    if record.eye_status == "CLOSED":
                        record.decision.issues.add("EYES_CLOSED")
                    if ("BLUR" in record.decision.issues or
                            "EYES_CLOSED" in record.decision.issues):
                        if not getattr(face_analyzer, "review_only", False):
                            record.decision.auto_keep = False
                        else:
                            record.diagnostics.append("MODEL_REVIEW_ONLY_NO_AUTO_REJECT")
                except Exception as exc:
                    record.eye_status = "UNKNOWN"
                    record.diagnostics.append(f"FACE_MODEL_ERROR:{type(exc).__name__}")
            else:
                record.eye_status = "UNAVAILABLE"
            if getattr(opts, "workflow_version", 2) >= 3:
                from .models.variant_landmarks import measure_variants
                pose_start = perf_counter()
                if frame_lease is None:
                    measure_variants(record, rgb, should_cancel=should_cancel)
                else:
                    measure_variants(record, rgb, should_cancel=should_cancel,frame_lease=frame_lease)
                timing.mark("POSE_HAND_STACK", elapsed_ms=round((perf_counter()-pose_start)*1000,3))
            if opts.workflow_version >= 3:
                # Tie newly measured pixels to their hash even when the camera
                # card or a copying process changes the file during inference.
                verify = family if observation_key is not None and publish_raw else (asset.path,)
                after = measured("ASSET_SOURCE_HASH",capture_source_fingerprints,verify,should_cancel,purpose="post")
                if any(fingerprints[path] != fingerprint for path, fingerprint in after.items()):
                    raise OSError("SOURCE_CHANGED_DURING_ANALYSIS")
                canonical_thumbnail_verified = True
                save_thumbnail(primary)
            publish_measured = True
    except FingerprintCancelled:
        raise
    except UnsupportedRawPreview as exc:
        record.status = "UNSUPPORTED"
        record.eye_status = "UNKNOWN"
        record.decision.issues.add("RAW_UNSUPPORTED")
        record.diagnostics.append(str(exc))
    except Exception as exc:
        if opts.workflow_version >= 3:
            record = PhotoAnalysis(asset=asset, decision=PhotoDecision(asset_id=asset.asset_id))
        record.status = "UNREADABLE"
        record.decision.auto_keep = False
        record.decision.issues.add("UNREADABLE")
        record.diagnostics.append(f"IMAGE_READ_FAILED:{type(exc).__name__}:{exc}")
    finally:
        if frame_lease is not None:
            frame_lease.close()
    record.workflow_version = opts.workflow_version
    update_face_check_issue(record.decision, record.diagnostics, record.quality_evidence,
                            opts.workflow_version, opts.eye_sensitivity or opts.blur_sensitivity, record.face_evidence)
    if opts.workflow_version >= 3:
        record.decision.issues.discard("PAIR_CONFLICT")
        record.diagnostics = [d for d in record.diagnostics if d != "PAIR_CONFLICT"]
        if asset.pair_conflict:
            record.decision.issues.add("PAIR_CONFLICT")
            record.diagnostics.append("PAIR_CONFLICT")
    if opts.workflow_version >= 3:
        from .domain.evidence_v5 import validate_observation
        from .media.subject_quality import measure_subject_quality
        record.quality_evidence["raw_evidence_v5"] = validate_observation(record)
        measured("ASSET_SUBJECT_QUALITY",measure_subject_quality,record,rgb if record.status == "OK" else None)
    if canonical_thumbnail_verified:
        from .media.motion_blur import confirm_severe_raw_motion, measure_severe_raw_motion, severe_raw_motion_scope
        if severe_raw_motion_scope(record, opts):
            q = record.quality_evidence
            evidence = measured("ASSET_SEVERE_RAW_MOTION", measure_severe_raw_motion,
                                record.thumbnail_png, q.get("global_blur", {}), q.get("motion_blur", {}))
            if evidence is not None and opts.decision_policy.get("raw_quality_version") in (2, 3):
                # Only the borderline candidates need source pixels on a warm replay.
                from .workflows.reclassification_evidence import source_matches_saved

                source_rgb = rgb
                if source_rgb is None:
                    try:
                        source_rgb = measured("ASSET_MOTION_SOURCE_PREVIEW", load_rgb, asset.path)
                    except (OSError, ValueError, UnsupportedRawPreview):
                        pass
                    if not source_matches_saved(record, should_cancel=should_cancel):
                        q["source_requires_reanalysis"] = True
                        publish_measured = False
                        source_rgb = None
                evidence = (measured("ASSET_SEVERE_MOTION_CONFIRM", confirm_severe_raw_motion,
                                     source_rgb, evidence["angle"]) if source_rgb is not None else None)
            if evidence is not None:
                q["severe_raw_motion"] = evidence
    if opts.workflow_version == 3 and opts.decision_policy:
        from .culling.decision_policy import evaluate
        evaluate(record, opts)
    if observation_key is not None and publish_raw and publish_measured and record.status == "OK":
        try:
            stored = measured("ASSET_RAW_STORE",checkpoint_store.put_observation,observation_key,record,should_cancel=should_cancel)
            timing.mark("RAW_OBSERVATION_STORE", stored=stored)
        except sqlite3.Error as exc:
            timing.mark("RAW_OBSERVATION_STORE", stored=False, error=type(exc).__name__)
    if on_sample is not None:
        from .workflows.events import progress_outcome

        on_sample((asset.asset_id, started, active_time(), progress_outcome(record), origin))
    timing.mark("ASSET_DONE", origin=origin, status=record.status, elapsed_ms=round((perf_counter()-stage_start)*1000,3),
                **({"analysis_pass":"final_verify" if publish_raw else "initial"} if selector_version==4 else {}))
    return record


def finalize_groups(results, opts, checkpoint_store=None, should_cancel=None, on_group_progress=None,
                    *, force_cold=False, strategy=None, streamed_scenes=None):
    from .culling.groups import DuplicateService
    from .models.embeddings import CandidateVerifier
    verifier = (CandidateVerifier.configured(store=checkpoint_store, should_cancel=should_cancel,
                                             read_vectors=not force_cold)
                if opts.duplicate_sensitivity > 0 else None)
    from .otis_profiles import delivery_enabled
    identity = None
    if delivery_enabled(opts):
        from .models.face_identity import IdentityRun
        identity = IdentityRun(checkpoint_store, should_cancel=should_cancel)
    DuplicateService(verifier, should_cancel=should_cancel, on_progress=on_group_progress,
                     identity_run=identity, **({"strategy":strategy} if strategy is not None else {})).apply_groups(results, opts, streamed_scenes=streamed_scenes)


def analyze_folder(
    source_root: Path,
    settings: CullingSettings | None = None,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    on_photo: Callable[[PhotoAnalysis, int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    face_analyzer: object | None = None,
    assets_override: Sequence[PhotoAsset] | None = None,
    checkpoint_store: object | None = None,
    resume_cached: bool = False,
    force_cold: bool = False,
    on_live_groups: Callable[[list[PhotoAnalysis]], None] | None = None,
    on_group_progress: Callable[[int, int], None] | None = None,
    on_sample=None,
    active_time=None,
    on_phase=None,
) -> list[PhotoAnalysis]:
    """Analyze JPG-like files without making any writes to their source paths."""
    opts = settings or CullingSettings()
    if assets_override is not None:
        assets = list(assets_override)
    elif opts.workflow_version >= 3:
        from .sources.scanner import ScanOptions, SourceScanner
        from .sources.compat import to_legacy_assets
        from .workflows.stream_analysis import source_roots
        raw_only = opts.source_mode == "RAW_ONLY"
        roots = source_roots(None if raw_only else source_root,
                             source_root if raw_only else None, opts.source_mode)
        report = SourceScanner().scan(roots, ScanOptions(recursive=opts.recursive_scan, exact_case_ids=True))
        assets = to_legacy_assets(report, roots)
    else:
        assets = scan_folder(source_root, mode=opts.source_mode, recursive=opts.recursive_scan)
    from .workflows.events import RunPhase

    if on_phase is not None:
        on_phase(RunPhase.ANALYZING)
    results: list[PhotoAnalysis] = []
    if checkpoint_store is not None and (force_cold or not resume_cached):
        checkpoint_store.clear()
    for i, asset in enumerate(assets, start=1):
        if should_cancel is not None and should_cancel():
            return results
        try:
            record = analyze_asset(asset, opts, face_analyzer=face_analyzer,
                                   should_cancel=should_cancel, checkpoint_store=checkpoint_store,
                                   resume_cached=resume_cached, force_cold=force_cold,
                                   on_sample=on_sample, active_time=active_time)
        except FingerprintCancelled:
            return results
        if should_cancel is not None and should_cancel():
            return results
        if checkpoint_store is not None:
            checkpoint_store.put(record)
        results.append(record)
        # Emit a snapshot, not the mutable object later modified by group ranking.
        # Qt queued signals receive this without racing worker-side mutations.
        if on_photo:
            on_photo(deepcopy(record), i, len(assets))
        if on_progress:
            on_progress(i, len(assets))
        if (on_live_groups is not None and 2 <= i < len(assets)
                and (i <= 16 or i % 16 == 0)):
            # Provisional bounded windows; final grouping still uses the whole run.
            recent = deepcopy(results[-128:])
            apply_duplicate_groups(recent, opts, provisional=True)
            on_live_groups(recent)
    if should_cancel is not None and should_cancel():
        return results
    if on_phase is not None:
        on_phase(RunPhase.GROUPING)
    try:
        finalize_groups(results, opts, checkpoint_store, should_cancel, on_group_progress,
                        force_cold=force_cold)
    except FingerprintCancelled:
        pass
    return results
