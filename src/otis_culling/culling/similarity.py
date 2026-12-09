"""Candidate gates for 256-bit perceptual hashes, color and capture time."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import dist, isfinite
from ..analysis import hamming_distance256


_HEURISTIC_THRESHOLDS = ((25, 24), (50, 48), (75, 60), (100, 72))
GROUPING_VERSION = "otis-burst-v3-pilot"


class PairDecision(Enum):
    SEPARATE = 0
    MATCH = 1
    AMBIGUOUS = 2


@dataclass(frozen=True)
class CandidateEvidence:
    phash: bytes | None
    timestamp_seconds: float | None
    color_signature: tuple[float, ...] | None


def p_hash_limit(sensitivity: int) -> int | None:
    if sensitivity <= 0:
        return None
    if sensitivity > 100:
        raise ValueError("SENSITIVITY_OUT_OF_RANGE")
    return next(value for cutoff, value in _HEURISTIC_THRESHOLDS if sensitivity <= cutoff)


def classify_pair(a: CandidateEvidence, b: CandidateEvidence, *, sensitivity: int = 50,
                  max_seconds: float = 10.0) -> PairDecision:
    limit = p_hash_limit(sensitivity)
    if limit is None or a.phash is None or b.phash is None:
        return PairDecision.SEPARATE
    if not a.color_signature or not b.color_signature or len(a.color_signature) != len(b.color_signature):
        return PairDecision.SEPARATE
    color = dist(a.color_signature, b.color_signature)
    if not isfinite(color) or color > 80:
        return PairDecision.SEPARATE
    if a.timestamp_seconds is None or b.timestamp_seconds is None:
        # Imported files often share a filesystem timestamp. Without camera time
        # require a nearly identical hash and close color before suggesting a group.
        distance = hamming_distance256(a.phash, b.phash)
        if distance <= min(limit, 24) and color <= 30:
            return PairDecision.MATCH
        if distance <= min(limit, 48) and color <= 45:
            return PairDecision.AMBIGUOUS
        return PairDecision.SEPARATE
    gap = abs(a.timestamp_seconds - b.timestamp_seconds)
    if not isfinite(gap) or gap > max_seconds:
        return PairDecision.SEPARATE
    distance = hamming_distance256(a.phash, b.phash)
    if distance <= limit:
        return PairDecision.MATCH
    if gap <= 2 and color <= 35 and distance <= min(72, limit + 16):
        return PairDecision.MATCH
    if color <= 55:
        # Zoom and reframing move the hash far; DINOv2 verifies the scene instead (D2).
        return PairDecision.AMBIGUOUS
    return PairDecision.SEPARATE


def similarity_gate(a: CandidateEvidence, b: CandidateEvidence, *, sensitivity: int = 50,
                    max_seconds: float = 10.0) -> bool:
    return classify_pair(a, b, sensitivity=sensitivity, max_seconds=max_seconds) is PairDecision.MATCH


def scene_candidate(a, b, sensitivity, *, verify):
    """Candidate breadth is independent of confirmation inside a scene."""
    result = classify_pair(a, b, sensitivity=sensitivity)
    if result is PairDecision.MATCH:
        return True
    if result is PairDecision.AMBIGUOUS:
        return bool(verify()) or (hamming_distance256(a.phash, b.phash) <= 48 and dist(a.color_signature, b.color_signature) <= 45)
    # Close visual neighbors can belong to two cameras with unrelated clocks.
    return (a.phash is not None and b.phash is not None and a.color_signature and b.color_signature
            and len(a.color_signature) == len(b.color_signature)
            and hamming_distance256(a.phash, b.phash) <= min(40, p_hash_limit(sensitivity))
            and dist(a.color_signature, b.color_signature) <= 30)
