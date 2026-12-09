"""Validated explicit local provider selection, no unlicensed default model discovery."""
from __future__ import annotations

from pathlib import Path

from .manifest import verify_model_manifest


def permitted_local_provider(face_path:Path|None)->bool:
    if face_path is None:
        return False
    return verify_model_manifest(face_path).approved
