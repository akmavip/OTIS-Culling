"""Project verified image measurements into a decision-independent cache payload."""
from __future__ import annotations

from base64 import b64decode
from copy import deepcopy
import json
from math import isfinite

from ..core import PhotoDecision
from ..engine import PhotoAnalysis
from .observation_cache import observation_key


VERSION = 1
_FAMILY_SCOPE = dict(raw_schema=VERSION, provider="family", models=[], preprocess="family", settings={})
_FACE_SCHEMA = "face-observations-v1"
_FACE_FIELDS = (
    "face_id", "face_region", "face_width_px", "face_area_px", "validity", "measurement",
    "ear", "left_ear", "right_ear", "eye_regions", "eye_rule", "squint", "smile",
    "blink_score", "left_blink_score", "right_blink_score", "pitch", "yaw", "head_direction",
    "normalized_face_blur", "jaw_open", "mouth_frown", "brow_down", "cheek_squint",
    "eye_look_down", "eye_blink_left", "eye_blink_right", "expression", "region_boxes",
    "visibility_measured", "region_signatures", "face_signature", "luma", "eye_crop_jpeg",
    "eye_gaze_measured", "facial_measurement_version", "semantic_regions", "parser_sha256",
)
_FACE_META = (
    "schema_version", "review_only", "model_provider", "model_sha256", "preprocess_version",
    "blink_model_sha256", "blink_preprocess_version", "locator_sha256", "parser_status", "provider_health",
)
_POSE_FIELDS = (
    "center", "shoulder_px", "head", "region", "face_index", "orientation", "head_visible_indices",
    "edge_landmarks", "back_view", "pose", "wrists", "hands", "hand_state",
)
_BLUR_FIELDS = (
    "laplacian_variance", "gray_std", "planar_residual_std", "local_structure_std", "algorithm_version",
)
_FRAME_FIELDS = ("measured_degrees", "confidence", "abstention_reason", "method")
_MOTION_FIELDS = ("laplacian", "ratio", "angle")
_PAYLOAD_FIELDS = frozenset({"version", "family", "geometry", "phash", "color_signature",
                             "sharpness", "face", "quality", "diagnostics"})
_TECHNICAL_DIAGNOSTICS = frozenset({
    "FACES_LOCATED_WITHOUT_EYE_LANDMARKS", "MODEL_PROVIDER_UNCALIBRATED_REVIEW_ONLY",
    "OFFICIAL_MODEL_RESEARCH_ONLY",
})
_PROVIDER_FAILURES = frozenset({
    "INFERENCE_ERROR", "MODEL_ERROR", "DIGEST_MISMATCH", "FACE_INFERENCE_FAILED",
})


def _select(data, fields, required=()):
    if not isinstance(data, dict) or not set(required).issubset(data):
        raise ValueError("Missing observation fields")
    return {field: data[field] for field in fields if field in data}


def _numeric(values):
    return all(type(value) in (int, float) and isfinite(value) for value in values)


def _sequence(values, length):
    return isinstance(values, (list, tuple)) and len(values) == length and _numeric(values)


def _project_face(evidence):
    if evidence.get("schema_version") != _FACE_SCHEMA:
        raise ValueError("Missing face measurement schema")
    meta = _select(evidence, _FACE_META, ("schema_version", "review_only"))
    if any(code in _PROVIDER_FAILURES for code in meta.get("provider_health", {}).values()):
        raise ValueError("Incomplete face provider measurements")
    faces = [_select(face, _FACE_FIELDS, ("face_id", "face_region", "face_width_px", "validity"))
             for face in evidence["face_observations"]]
    ids = {face["face_id"] for face in faces}
    if (len(ids) != len(faces) or any(not isinstance(key, str) or not key for key in ids)
            or any(not _sequence(face["face_region"], 4) for face in faces)):
        raise ValueError("Invalid face identity or region")
    return {**meta, "face_observations": faces}


def _project_variant(evidence):
    required = ("version", "status", "size", "frame", "people")
    output = _select(evidence, (*required, "high_resolution_attempted"), required)
    if (evidence["version"] != 1 or evidence["status"] not in {"MEASURED", "UNKNOWN"}
            or evidence.get("diagnostic") or not _sequence(evidence["size"], 2)
            or len(b64decode(evidence["frame"], validate=True)) != 32 * 32 * 4):
        raise ValueError("Incomplete body or frame measurement")
    output["people"] = [_select(person, _POSE_FIELDS, ("center", "region", "face_index", "pose", "hands"))
                        for person in evidence["people"]]
    if "body_edge_mask" in evidence:
        from ..models.body_edge_mask import MODEL_SHA256, VERSION as MASK_VERSION

        fields = ("version", "model_sha256", "matches")
        mask = _select(evidence["body_edge_mask"], fields, fields)
        if mask["version"] != MASK_VERSION or mask["model_sha256"] != MODEL_SHA256:
            raise ValueError("Unrecognized body mask")
        geometry = ("body_index", "seed_px", "bbox_px", "skin_pixels", "clothes_pixels", "side",
                    "border_pixels", "border_range_px")
        mask["matches"] = [_select(match, geometry, geometry) for match in mask["matches"]]
        output["body_edge_mask"] = mask
    return output


def _project_exposure(evidence):
    return _select(
        evidence, ("state", "reason", "pixels", "luma_mean", "contrast_std", "dark_fraction",
                   "clipped_fraction", "luma_histogram"), ("state",),
    )


def _project_subject(evidence, faces, people):
    from ..media.subject_quality import VERSION as SUBJECT_VERSION

    if evidence["version"] != SUBJECT_VERSION:
        raise ValueError("Unrecognized subject measurements")
    objects = evidence["object_quality"]
    raw_focus = _select(objects["focus"], _BLUR_FIELDS, _BLUR_FIELDS)
    required = ("kind", "box", "focus", "eyes", "exposure", "regions", "occlusion")
    source = evidence["regions"]
    expected = {face["face_id"]: ("face", face["face_region"]) for face in faces}
    expected.update({f"body-{i}": ("body", person["region"]) for i, person in enumerate(people)})
    regions = {}
    for key, (kind, box) in expected.items():
        region = _select(source[key], required, required)
        if region["box"] != box or region["kind"] != kind:
            raise ValueError("Subject metrics and regions disagree")
        region["focus"] = _select(region["focus"], (
            "state", "reason", "value", "unit", "measured_width_px", "source",
        ), ("state",))
        region["eyes"] = _select(region["eyes"], ("state", "measurements", "reason"), ("state",))
        region["occlusion"] = _select(region["occlusion"], ("state", "regions", "reason"), ("state",))
        region["exposure"] = _project_exposure(region["exposure"])
        region["regions"] = {name: _project_exposure(data) for name, data in region["regions"].items()}
        regions[key] = region
    return {"version": SUBJECT_VERSION, "regions": regions, "object_quality": {
        "exposure": _project_exposure(objects["exposure"]), "focus": raw_focus,
        "motion": _select(objects["motion"], _MOTION_FIELDS, _MOTION_FIELDS),
        "tilt": _select(objects["tilt"], _FRAME_FIELDS, _FRAME_FIELDS),
    }}


def _project_quality(evidence, faces):
    exposure_fields = ("low_luma_fraction", "luma_histogram")
    exposure = _select(evidence["exposure"], exposure_fields, exposure_fields)
    if not _numeric((evidence["glare_fraction"], exposure["low_luma_fraction"])):
        raise ValueError("Invalid exposure measurement")
    variant = _project_variant(evidence["variant_observation"])
    return {
        "algorithm_version": evidence["algorithm_version"], "glare_fraction": evidence["glare_fraction"],
        "exposure": exposure, "global_blur": _select(evidence["global_blur"], _BLUR_FIELDS, _BLUR_FIELDS),
        "frame_tilt": _select(evidence["frame_tilt"], _FRAME_FIELDS, _FRAME_FIELDS),
        "motion_blur": _select(evidence["motion_blur"], _MOTION_FIELDS, _MOTION_FIELDS),
        "variant_observation": variant,
        "subject_quality_raw_v5": _project_subject(evidence["subject_quality_raw_v5"], faces, variant["people"]),
    }


def _family_key(asset, fingerprints):
    return observation_key(fingerprints, _FAMILY_SCOPE, family=(asset.path, *asset.companions))


def encode_raw_observation(record: PhotoAnalysis) -> dict | None:
    """Return validated raw measurements, or decline to cache incomplete inputs."""
    from .analysis_checkpoints import retryable_analysis

    if (record.status != "OK" or record.workflow_version != 3 or record.asset.pair_conflict
            or retryable_analysis(record) or not record.asset.is_readable
            or not isinstance(record.phash, bytes) or len(record.phash) != 32
            or not _numeric((record.sharpness,)) or not _sequence(record.color_signature, 6)):
        return None
    evidence = record.face_evidence
    diagnostics = set(record.diagnostics).union(evidence.get("diagnostics", ()))
    if any(code.startswith(("BODY_EDGE_MASK_FAILED", "MODEL_LICENSE_", "MODEL_HASH_MISMATCH",
                            "MODEL_MANIFEST_")) for code in diagnostics):
        return None
    try:
        face = _project_face(evidence)
        faces = face["face_observations"]
        if not faces and record.eye_status != "NO_FACE":
            return None
        payload = {
            "version": VERSION, "family": _family_key(record.asset, record.source_fingerprints),
            "geometry": [record.asset.width, record.asset.height, record.asset.source_dimensions_known],
            "phash": record.phash.hex(), "color_signature": record.color_signature, "sharpness": record.sharpness,
            "face": face, "quality": _project_quality(record.quality_evidence, faces),
            "diagnostics": sorted(diagnostics & _TECHNICAL_DIAGNOSTICS),
        }
        # Convert tuple-valued cold observations to the same representation as SQLite JSON.
        return json.loads(json.dumps(payload, allow_nan=False))
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        return None


def restore_raw_observation(payload, asset, fingerprints) -> PhotoAnalysis | None:
    """Bind raw evidence to a fresh verified asset and create an unlocked decision."""
    if (not isinstance(payload, dict) or payload.keys() != _PAYLOAD_FIELDS or type(payload["version"]) is not int
            or payload["version"] != VERSION or asset.pair_conflict or not asset.is_readable):
        return None
    try:
        if payload["family"] != _family_key(asset, fingerprints):
            return None
        width, height, dimensions_known = payload["geometry"]
        if (type(width) is not int or type(height) is not int or min(width, height) <= 0
                or type(dimensions_known) is not bool
                or (asset.source_dimensions_known and (asset.width, asset.height) != (width, height))):
            return None
        phash = bytes.fromhex(payload["phash"])
        original = deepcopy(payload)
        face = _project_face(original["face"])
        faces = face["face_observations"]
        quality = _project_quality(original["quality"], faces)
        if (len(phash) != 32 or not _sequence(original["color_signature"], 6)
                or not _numeric((original["sharpness"],))
                or not isinstance(original["diagnostics"], list)
                or any(code not in _TECHNICAL_DIAGNOSTICS for code in original["diagnostics"])
                or original["face"] != face or original["quality"] != quality):
            return None
        json.dumps(original, allow_nan=False)
        # GlobalBlurObservation requires a status. Replay classifies the restored measurement.
        quality["global_blur"]["status"] = "UNKNOWN"
        quality["subject_quality_raw_v5"]["object_quality"]["focus"]["status"] = "UNKNOWN"
        eye_status = "UNKNOWN" if faces else "NO_FACE"
        for entry in faces:
            entry["visibility"] = deepcopy(entry.get("visibility_measured", {}))
            if "eye_gaze_measured" in entry:
                entry["eye_gaze"] = entry["eye_gaze_measured"]
        regions = [entry["face_region"] for entry in faces if entry["face_region"][2] and entry["face_region"][3]]
        face.update(eye_status=eye_status, face_count=len(faces), face_regions=regions)
        return PhotoAnalysis(
            asset=asset, decision=PhotoDecision(asset_id=asset.asset_id), sharpness=original["sharpness"],
            phash=phash, color_signature=tuple(original["color_signature"]), eye_status=eye_status,
            face_count=len(faces), face_regions=regions, diagnostics=original["diagnostics"],
            source_fingerprints=deepcopy(fingerprints), face_evidence=face, quality_evidence=quality,
            workflow_version=3,
        )
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        return None
