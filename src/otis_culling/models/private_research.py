"""Allow a pinned official MediaPipe model for PRIVATE, non-released research.

The Google documentation tells users how to download/use the model, but the
bundle's redistribution/license terms have not been conclusively established.
A SHA match proves only identity, not licensing or model accuracy.
Never enable automatic rejection or commercial redistribution through this
research-only authorization.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path


GOOGLE_FACE_MODEL_SHA256 = (
    "64184e229b263107bc2b804c6625db"
    "1341ff2bb731874b0bcc2fe6544e0bc9ff"
)
GOOGLE_FACE_MODEL_SOURCE = (
    "https://storage.googleapis.com/mediapipe-models/"
    "face_landmarker/face_landmarker/float16/1/face_landmarker.task"
)
PRIVATE_RESEARCH_OPT_IN = "PRIVATE_RESEARCH_OPT_IN.txt"


@dataclass(frozen=True)
class ResearchAuthorization:
    allowed: bool
    diagnostic: str
    sha256_hex: str | None = None
    auto_reject_allowed: bool = False
    redistribution_allowed: bool = False


def validate_private_face_research(
    model_path: Path, opt_in_path: Path
) -> ResearchAuthorization:
    source = Path(model_path)
    opt_in = Path(opt_in_path)
    if not (opt_in.is_file() and not opt_in.is_symlink()):
        return ResearchAuthorization(False, "PRIVATE_RESEARCH_NOT_OPTED_IN")
    if opt_in.read_text(encoding="ascii").strip() != "LOCAL_EVALUATION_ONLY":
        return ResearchAuthorization(False, "PRIVATE_RESEARCH_OPT_IN_INVALID")
    if not source.is_file() or source.is_symlink():
        return ResearchAuthorization(False, "RESEARCH_MODEL_UNAVAILABLE")
    if hasattr(source, "is_junction") and source.is_junction():
        return ResearchAuthorization(False, "RESEARCH_MODEL_UNTRUSTED_PATH")
    digest = sha256()
    try:
        with source.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return ResearchAuthorization(False, "RESEARCH_MODEL_UNAVAILABLE")
    actual = digest.hexdigest()
    if actual != GOOGLE_FACE_MODEL_SHA256:
        return ResearchAuthorization(False, "RESEARCH_MODEL_HASH_MISMATCH", actual)
    return ResearchAuthorization(
        True, "OFFICIAL_MODEL_HASH_VERIFIED_RESEARCH_ONLY",
        actual, auto_reject_allowed=False, redistribution_allowed=False
    )
