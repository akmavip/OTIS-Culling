"""Identity of the pinned reference models (DINO, CLIP, YuNet, Blink, PCA) in the models folder."""
from __future__ import annotations

from hashlib import file_digest
import os
from pathlib import Path

from .installed import file_identity, model_directory

REFERENCE_FILES = {
    "dino": ("dinov2_small_uint8.onnx", "c179f8f7f592449c4c1bca4cd124a7538021428c5ffb89afde9503935b197efb"),
    "clip": ("clip_vision_uint8.onnx", "b95448754a6ae56964ec80c570c80bb9863787ee85f51b664abed8c0e5f22a7a"),
    "yunet": ("face_detection_yunet_2023mar.onnx", "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "blink": ("blinkcnn.onnx", "6ae7083ad1883c5ab512d559764a9db14a45df441f189a32fd5269bf538a56b4"),
    "pca": ("pca_dinov2_32.npz", "67caf012c1d14240116be14339bfb32e49518e4e8c97f2fbd7c75905ab627414"),
}


def pilot_path(kind):
    return model_directory() / REFERENCE_FILES[kind][0]


def configured_group_mode():
    """V5 health requires the shipped default even if its file is missing."""
    return os.environ.get("OTIS_CULLING_GROUP_MODE", "dino").casefold()


def group_mode():
    mode = os.environ.get("OTIS_CULLING_GROUP_MODE")
    if mode is not None:
        return mode.casefold()
    if pilot_path("dino").is_file():
        return "dino"
    return "off"


def pilot_identity():
    mode = group_mode()
    kinds = ["blink", "yunet"]
    if mode in ("dino", "dino-clip"):
        kinds.extend(("dino", "pca"))
    if mode == "dino-clip":
        kinds.append("clip")
    paths = {kind: pilot_path(kind) for kind in kinds}
    override = os.environ.get("OTIS_CULLING_BLINKCNN")
    if override:
        paths["blink"] = Path(override).resolve()
    return mode, {kind: file_identity(path) for kind, path in paths.items()}


def verified_pilot_file(path, kind):
    expected = pilot_path(kind)
    if path is None or expected is None or Path(path) != expected:
        return False
    try:
        with expected.open("rb") as file:
            return file_digest(file, "sha256").hexdigest() == REFERENCE_FILES[kind][1]
    except OSError:
        return False


def blink_signature(path):
    """Identify the explicitly selected reference or an approved local manifest."""
    if path is None:
        return None
    if verified_pilot_file(path, "blink"):
        return REFERENCE_FILES["blink"][1], "otis-culling-blink-rgb64-raw-v1"
    from .manifest import verify_model_manifest
    auth = verify_model_manifest(path)
    if auth.approved and auth.manifest:
        return auth.manifest.sha256.casefold(), auth.manifest.preprocess_version
    return None
