"""CM08: verify local model provenance, hash, preprocessing and license."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path


_LICENSES={"MIT","Apache-2.0","BSD-3-Clause","CC0-1.0","USER_LICENSED"}


@dataclass(frozen=True)
class ModelManifest:
    model_id: str
    sha256: str
    license: str
    preprocess_version: str


@dataclass(frozen=True)
class ModelAuthorization:
    approved: bool
    diagnostic: str | None
    manifest: ModelManifest | None = None
    # Research adapter authorization is NOT ML safety/accuracy approval.
    auto_reject_allowed: bool = False


def verify_model_manifest(weight_path: Path) -> ModelAuthorization:
    file=Path(weight_path)
    if not file.is_file():
        return ModelAuthorization(False,"MODEL_UNAVAILABLE")
    sidecar=file.with_name(file.name+".manifest.json")
    if not sidecar.is_file():
        return ModelAuthorization(False,"MODEL_MANIFEST_MISSING")
    try:
        raw=json.loads(sidecar.read_text(encoding="utf-8"))
        model=ModelManifest(**raw)
    except (OSError,ValueError,TypeError):
        return ModelAuthorization(False,"MODEL_MANIFEST_INVALID")
    if not model.model_id or not model.preprocess_version or model.license not in _LICENSES:
        return ModelAuthorization(False,"MODEL_LICENSE_UNVERIFIED")
    if model.license=="USER_LICENSED" and not (file.parent/"LICENSE_EVIDENCE.txt").is_file():
        return ModelAuthorization(False,"MODEL_LICENSE_EVIDENCE_MISSING")
    digest=sha256()
    try:
        with file.open("rb") as source:
            for block in iter(lambda:source.read(1024*1024),b""):
                digest.update(block)
    except OSError:
        return ModelAuthorization(False,"MODEL_UNAVAILABLE")
    if digest.hexdigest().lower()!=model.sha256.lower():
        return ModelAuthorization(False,"MODEL_HASH_MISMATCH")
    return ModelAuthorization(True,None,model)
