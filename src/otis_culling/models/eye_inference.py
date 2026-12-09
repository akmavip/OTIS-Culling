"""CM08: preserve known original eye rules without claiming calibrated accuracy."""
from __future__ import annotations

from dataclasses import dataclass

from ..face import classify_eye_metrics


@dataclass(frozen=True)
class EyeClassificationInput:
    ear: float | None
    squint: float | None
    blink_score: float | None
    pitch: float | None


@dataclass(frozen=True)
class EyeObservation:
    status: str
    auto_reject_allowed: bool = False


class EyeClassifier:
    def classify(self,eye:EyeClassificationInput,sensitivity:int=67)->EyeObservation:
        status=classify_eye_metrics(
            ear=eye.ear,squint=eye.squint,blink_score=eye.blink_score,
            pitch=eye.pitch,sensitivity=sensitivity,
        )
        return EyeObservation(status)
