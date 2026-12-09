"""Resolve the pinned open model in source and frozen one-file installations."""
from __future__ import annotations
from pathlib import Path
import sys
from .manifest import verify_model_manifest

FACE_SHA256 = "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"

def bundled_face_candidate()->Path:
    root=Path(getattr(sys,"_MEIPASS",Path(__file__).resolve().parents[3]))
    return root/"assets"/"models"/"face_landmarker.task"

def bundled_face_model()->Path|None:
    candidate=bundled_face_candidate()
    if not (candidate.parent/"LICENSE-Apache-2.0.txt").is_file():
        return None
    authorization=verify_model_manifest(candidate)
    if not authorization.approved:
        return None
    # Only the pinned official bundle is an implicit built-in provider.
    # Custom models must use an explicit user-selected location.
    if authorization.manifest.sha256!=FACE_SHA256:
        return None
    return candidate
