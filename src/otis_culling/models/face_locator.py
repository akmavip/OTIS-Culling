"""Optional CPU face boxes for frames without landmarks, for manual review."""
from __future__ import annotations

from .pilot_assets import pilot_path, verified_pilot_file
from ..diagnostics.timing import timed


class FaceLocator:
    def __init__(self, score_threshold: float = .85):
        self.model = None
        self.failure = "YUNET_UNAVAILABLE"
        path = pilot_path("yunet")
        if verified_pilot_file(path, "yunet"):
            import cv2
            import numpy as np
            try:
                # Load from memory: OpenCV cannot open non-ASCII file paths on
                # Windows, and the app folder may live under any Unicode path.
                weights = np.frombuffer(path.read_bytes(), np.uint8)
                self.model = cv2.FaceDetectorYN.create(
                    "onnx", weights, np.empty(0, np.uint8), (320, 320), score_threshold)
                self.failure = None
            except (cv2.error, OSError) as exc:
                self.model = None
                self.failure = f"YUNET_LOAD_FAILED:{type(exc).__name__}"

    @timed("YUNET_LOCATOR")
    def locate(self, rgb):
        if self.model is None:
            return []
        import cv2
        height, width = rgb.shape[:2]
        scale = min(1.0, 1440 / max(width, height))
        frame = cv2.resize(rgb, (max(1, round(width*scale)), max(1, round(height*scale))),
                           interpolation=cv2.INTER_AREA) if scale < 1 else rgb
        h, w = frame.shape[:2]
        try:
            self.model.setInputSize((w,h))
            _, detections = self.model.detect(cv2.cvtColor(frame, cv2.COLOR_RGB2BGR))
        except cv2.error as exc:
            self.failure = f"YUNET_INFERENCE_FAILED:{type(exc).__name__}"
            return []
        boxes = []
        if detections is not None:
            for x,y,bw,bh,*_ in detections[:64]:
                left, top = max(0., float(x)/w), max(0., float(y)/h)
                right, bottom = min(1., float(x+bw)/w), min(1., float(y+bh)/h)
                if left < right and top < bottom:
                    boxes.append([left, top, right-left, bottom-top])
        return boxes
