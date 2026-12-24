"""Content identity for reusable raw observations."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import re


_SIGNATURE_FIELDS = ("raw_schema", "provider", "models", "preprocess", "settings")
_SHA256 = re.compile("[0-9A-Fa-f]{64}")
SAVED_MEASUREMENT_SIGNATURE = "raw_measurement_signature_v1"
_RAW_PROVIDERS = {
    "face": "CPU", "blink": "CPUExecutionProvider", "yunet": "OpenCV CPU",
    "pose": "MediaPipe CPU", "hand": "MediaPipe CPU", "parser": "CPUExecutionProvider",
}


def _package_version(name):
    try:
        return version(name)
    except PackageNotFoundError:
        return None


def production_measurement_signature(health, *, face_identity, blink_identity, require_probe=True):
    """Bind reusable pixels and landmarks to the preflighted runtime."""
    from .raw_observation import VERSION
    from ..models.body_edge_mask import VERSION as BODY_MASK_VERSION
    from ..models.face_parsing import MODEL_SHA256 as PARSER_SHA
    import cv2
    import numpy
    import onnxruntime
    import PIL

    entries = {entry["name"]: entry for entry in health}
    models, providers = {}, {}
    for name, supported_provider in _RAW_PROVIDERS.items():
        entry = entries.get(name, {})
        if name == "parser" and entry.get("status") == "MISSING":
            models[name] = None
            continue
        digest = entry.get("sha256")
        if (entry.get("status") != "OK" or (require_probe and entry.get("provider") != supported_provider)
                or not isinstance(digest, str) or not _SHA256.fullmatch(digest)):
            return None
        models[name] = digest.lower()
        providers[name] = supported_provider
    if (not face_identity.startswith(models["face"] + ":") or not blink_identity
            or blink_identity[0] != models["blink"] or models.get("parser") not in (None, PARSER_SHA)):
        return None
    mediapipe = _package_version("mediapipe")
    if mediapipe is None:
        return None
    return {
        "raw_schema": VERSION,
        "provider": providers,
        "models": models,
        "preprocess": {
            "hand": "preview-only-v1",
            "face": face_identity.split(":", 1)[1], "blink": blink_identity[1],
            "engine": "v5-upright-rgb1600-face-pose-roi-v1", "body_mask": BODY_MASK_VERSION,
            "opencv": cv2.__version__, "numpy": numpy.__version__, "pillow": PIL.__version__,
            "mediapipe": mediapipe, "onnxruntime": onnxruntime.__version__, "rawpy": _package_version("rawpy"),
            "opencl_runtime": os.environ.get("OPENCV_OPENCL_RUNTIME"),
        },
        "settings": {},
    }


def observation_key(
    fingerprints: Mapping[str, Mapping[str, object]],
    measurement_signature: Mapping[str, object],
    *,
    family: Sequence[str | Path],
) -> str:
    """Hash the verified primary, complete companion family and measurement identity.

    Pass the expected family as (asset.path, *asset.companions). Its first
    member is the primary source. Paths identify the supplied fingerprints
    but do not participate in the key. The caller supplies a JSON-compatible
    signature of the raw schema, providers, model digests, preprocessing and
    settings that affect measurement.
    """
    if isinstance(family, (str, bytes)):
        raise ValueError("Expected an explicit primary and companion family")
    members = tuple(str(path) for path in family)
    expected = set(members)
    if not members or len(expected) != len(members) or expected != fingerprints.keys():
        raise ValueError("Source fingerprints do not match the complete family")
    if any(measurement_signature.get(field) is None for field in _SIGNATURE_FIELDS):
        raise ValueError("Incomplete measurement signature")

    digests = []
    for path in members:
        digest = fingerprints[path].get("sha256")
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise ValueError(f"Invalid SHA-256 for source family member: {path}")
        digests.append(digest.lower())

    payload = {
        "key_schema": "otis-raw-observation-key-v1",
        "primary": digests[0],
        "companions": sorted(digests[1:]),
        "measurement": dict(measurement_signature),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(canonical.encode("utf-8")).hexdigest()
