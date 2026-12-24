"""Local face landmarks and optional BlinkCNN scores for measured review evidence."""
from __future__ import annotations

from pathlib import Path
import math
import os
import logging
import numpy as np
from PIL import Image

from .analysis import grayscale_900, normalized_face_blur, global_sharpness
from .core import CullingSettings
from .media.face_evidence import measure_upright_roi
from .models.face_crops import LOCATOR_SCORE, MIN_FACE_PX, extract_square, pick_center, square_crop, to_frame

logger = logging.getLogger(__name__)

LEFT_EYE = (33, 160, 158, 133, 153, 144)
RIGHT_EYE = (362, 385, 387, 263, 373, 380)
EAR_CLOSED_THRESHOLD = 0.13
SQUINT_SMILE_THRESHOLD = 0.75
BLINKCNN_MIDDLE_THRESHOLD = 0.30
PITCH_LOOKDOWN_EXCLUDE = 20.0
PITCH_HEAD_DOWN = 12.0


def eye_aspect_ratio(points: list[tuple[float, float]] | tuple[tuple[float, float], ...]) -> float | None:
    if len(points) != 6:
        raise ValueError("EAR_EXPECTS_SIX_POINTS")
    def distance(a, b):
        return math.hypot(points[a][0] - points[b][0], points[a][1] - points[b][1])
    width = distance(0, 3)
    if width < 1e-6:
        return None
    return (distance(1, 5) + distance(2, 4)) / (2 * width)


def blinkcnn_eye_tensor(image: np.ndarray, points: list[tuple[float, float]]) -> np.ndarray | None:
    """Original source-inspired per-eye crop and tensor layout B,T,C,H,W."""
    if len(points) != 6:
        raise ValueError("EYE_CROP_EXPECTS_SIX_POINTS")
    left = np.asarray(points[0], dtype=np.float64)
    right = np.asarray(points[3], dtype=np.float64)
    distance = float(np.linalg.norm(left - right))
    side = distance * 2.0
    if side < 4.0:
        return None
    center = (left + right) / 2.0
    half = side / 2.0
    rgb = np.asarray(image, dtype=np.uint8)
    crop = Image.fromarray(rgb, "RGB").crop((
        float(center[0] - half), float(center[1] - half),
        float(center[0] + half), float(center[1] + half)
    ))
    crop = crop.resize((64, 64), Image.Resampling.BILINEAR)
    array = np.asarray(crop, dtype=np.float32) / 255.0
    result = array.transpose(2, 0, 1)[None, None, :, :, :]
    return np.ascontiguousarray(result, dtype=np.float32)


def _tau(sensitivity: int) -> float | None:
    s = max(0, min(100, int(sensitivity)))
    if s == 0:
        return None
    anchors = ((33, 0.65), (67, 0.30), (100, -0.50))
    if s <= 33:
        return anchors[0][1]
    for (a, val), (b, dest) in zip(anchors, anchors[1:]):
        if s == b:
            return dest
        if s < b:
            return val + (dest - val) * (s - a) / (b - a)
    return anchors[-1][1]


def classify_eye_metrics(
    *,
    ear: float | None,
    squint: float | None,
    blink_score: float | None,
    pitch: float | None,
    sensitivity: int = 67,
) -> str:
    """Source rule order with a conservative no-model UNKNOWN fallback."""
    tau = _tau(sensitivity)
    if tau is None or ear is None or not math.isfinite(ear):
        return "UNKNOWN"
    if ear > EAR_CLOSED_THRESHOLD:
        return "OPEN"
    if squint is not None and squint >= SQUINT_SMILE_THRESHOLD and ear > 0.05:
        return "OPEN"
    if blink_score is not None and blink_score < tau:
        return "OPEN"
    if pitch is not None and pitch >= PITCH_LOOKDOWN_EXCLUDE:
        return "OPEN"
    if blink_score is None and ear > 0.09:
        return "UNKNOWN"
    if pitch is not None and pitch >= PITCH_HEAD_DOWN:
        return "HEAD_DOWN"
    return "CLOSED"


def default_model_paths() -> tuple[Path | None, Path | None]:
    """Resolve explicit local models or the verified open model bundle.

    Never automatically pick weights out of the original commercial app's
    extracted directory. Model provenance, license, and quality must be
    validated separately before production auto-rejection is enabled.
    """
    face_env = os.getenv("OTIS_CULLING_FACE_LANDMARKER")
    blink_env = os.getenv("OTIS_CULLING_BLINKCNN")
    face = Path(face_env) if face_env else None
    blink = Path(blink_env) if blink_env else None

    if blink is None:
        from .models.pilot_assets import pilot_path, verified_pilot_file
        candidate = pilot_path("blink")
        if verified_pilot_file(candidate, "blink"):
            blink = candidate

    # Permit a verified open model installed deliberately in app-private data.
    # Never inspect or borrow weights from the commercial application's files.
    if face is None and os.getenv("LOCALAPPDATA"):
        candidate = (Path(os.environ["LOCALAPPDATA"]) / "OTIS_CULLING" /
                     "models" / "face_landmarker.task")
        if (candidate.is_file() and not candidate.is_symlink() and
                not (hasattr(candidate, "is_junction") and candidate.is_junction())):
            from .models.manifest import verify_model_manifest
            from .models.private_research import (
                validate_private_face_research, PRIVATE_RESEARCH_OPT_IN
            )
            approved = verify_model_manifest(candidate).approved
            research = validate_private_face_research(
                candidate, candidate.parent / PRIVATE_RESEARCH_OPT_IN
            )
            # A pinned research-only model is never loaded implicitly into
            # every Qt worker. Explicit per-process opt-in avoids accidental
            # native MediaPipe initialization in unattended/release runs.
            research_enabled = os.getenv("OTIS_CULLING_ENABLE_FACE_RESEARCH") == "1"
            if approved or (research_enabled and research.allowed):
                face = candidate

    if face is None and not face_env:
        from .models.bundled import bundled_face_model
        face = bundled_face_model()

    return (
        face if face is not None and face.is_file() else None,
        blink if blink is not None and blink.is_file() else None,
    )


class LocalFaceAnalyzer:
    """MediaPipe landmark adapter with optional local CPU BlinkCNN scores."""

    review_only = True

    def __init__(
        self,
        landmarker_path: Path | None = None,
        blinkcnn_path: Path | None = None,
        settings: CullingSettings | None = None,
    ):
        self.landmarker_path = Path(landmarker_path) if landmarker_path else None
        self.blinkcnn_path = Path(blinkcnn_path) if blinkcnn_path else None
        self.settings = settings or CullingSettings()
        self.available = bool(self.landmarker_path and self.landmarker_path.is_file())
        self._detector = None
        self._locator = None
        self._parser = None
        self._session = None
        self._blink_input_name = None
        self._blink_failure = None
        self.error: str | None = None

    def _ensure(self):
        if not self.available or self._detector is not None:
            return
        try:
            import mediapipe as mp
            options = mp.tasks.vision.FaceLandmarkerOptions(
                base_options=mp.tasks.BaseOptions(model_asset_buffer=self.landmarker_path.read_bytes()),
                running_mode=mp.tasks.vision.RunningMode.IMAGE,
                num_faces=12,
                output_face_blendshapes=True,
                output_facial_transformation_matrixes=True,
            )
            self._detector = mp.tasks.vision.FaceLandmarker.create_from_options(options)
            if self.blinkcnn_path and self.blinkcnn_path.is_file():
                try:
                    import onnxruntime as ort
                    from .performance.session_factory import make_session
                    self._session = make_session(str(self.blinkcnn_path),"blink")
                    self._blink_input_name = self._session.get_inputs()[0].name
                except Exception as exc:
                    self._blink_failure = f"BLINK_LOAD_FAILED:{type(exc).__name__}"
                    logger.warning("BlinkCNN optional model failed: %s", exc)
        except Exception as exc:
            self.available = False
            self.error = f"{type(exc).__name__}:{exc}"
            logger.warning("Face landmark model unavailable: %s", exc)

    def _score_eyes(self, rgb: np.ndarray, points: list[tuple[float, float]]) -> list[float] | None:
        if self._session is None or self._blink_input_name is None:
            return None
        outputs = []
        try:
            for indices in (LEFT_EYE, RIGHT_EYE):
                crop = blinkcnn_eye_tensor(rgb, [points[i] for i in indices])
                if crop is None:
                    return None
                from .diagnostics.timing import measure_call
                y = measure_call("BLINKCNN",self._session.run,None,{self._blink_input_name:crop})[0]
                values = np.asarray(y)
                if values.size != 1 or not np.isfinite(values).all():
                    self._blink_failure = "BLINK_OUTPUT_SCHEMA"
                    return None
                outputs.append(float(values.item()))
            return outputs
        except Exception as exc:
            self._blink_failure = f"BLINK_INFERENCE_FAILED:{type(exc).__name__}"
            logger.warning("BlinkCNN crop/inference unavailable: %s", exc)
            return None

    def _measure_one(self, i, pts, blend, matrix, rgb, v3, parse=True):
        """Measure one located face. Returns (observation, region or None, blur or None)."""
        height, width = rgb.shape[:2]
        left_points = [pts[j] for j in LEFT_EYE]
        right_points = [pts[j] for j in RIGHT_EYE]
        if v3:
            # The original pair names use image-left/right. V3 labels anatomical sides.
            left_points, right_points = right_points, left_points
        left = eye_aspect_ratio(left_points)
        right = eye_aspect_ratio(right_points)
        ear = (left + right) / 2.0 if left is not None and right is not None else None
        squints = [blend[key] for key in ("eyeSquintLeft", "eyeSquintRight")
                   if key in blend]
        squint = max(squints) if squints else None
        # Pose source extraction not fully verified; don't invent pitch.
        pitch = yaw = None
        if matrix is not None:
            try:
                yaw = float(math.degrees(math.atan2(matrix[0, 2], matrix[2, 2])))
                # Conservative model pose indicator, not exact original value.
                pitch = float(math.degrees(math.atan2(-matrix[2, 1], matrix[2, 2])))
            except Exception:
                pitch = None
        smiles = [blend[k] for k in ("mouthSmileLeft", "mouthSmileRight") if k in blend]
        blink_scores = self._score_eyes(rgb, pts)
        blink = sum(blink_scores) / 2 if blink_scores else None
        x0 = max(0, int(min(x for x, _ in pts)))
        y0 = max(0, int(min(y for _, y in pts)))
        x1 = min(width, int(max(x for x, _ in pts)))
        y1 = min(height, int(max(y for _, y in pts)))
        blur = None
        face_box = None
        if x1 > x0 and y1 > y0:
            face_box = (x0 / width, y0 / height, (x1 - x0) / width, (y1 - y0) / height)
            roi = rgb[y0:y1, x0:x1]
            if roi.size:
                gray900 = grayscale_900(roi)
                gray = gray900.astype(np.float64)
                net = global_sharpness(roi, gray=gray900)
                sd = float(gray.std())
                blur = normalized_face_blur(net, sd, x1 - x0)
        item = {
            "face_id": f"face-{i}", "ear": ear,
            "left_ear": left, "right_ear": right,
            "eye_regions": {
                side: region
                for side, eye_points in (("left", left_points), ("right", right_points))
                if (region := measure_upright_roi(eye_points, image_size=(width, height)))
                is not None
            },
            "squint": squint, "blink_score": blink, "pitch": pitch,
            "eye_rule": 2, "smile": max(smiles) if smiles else None,
            "face_region": [x0/width, y0/height, max(0,x1-x0)/width, max(0,y1-y0)/height],
            "face_area_px": max(0,x1-x0) * max(0,y1-y0),
            "validity": "VALID" if all(
                math.dist(points[0], points[3]) >= 4
                and all(0 <= x < width and 0 <= y < height for x, y in points)
                for points in (left_points, right_points)
            ) else "UNKNOWN",
            "face_width_px": max(0, x1-x0),
            "normalized_face_blur": blur,
        }
        if v3:
            def _max(*names):
                values = [blend[n] for n in names if n in blend]
                return max(values) if values else None

            def _min(*names):
                values = [blend[n] for n in names if n in blend]
                return min(values) if values else None
            item.update(jaw_open=blend.get("jawOpen"),
                        mouth_frown=_max("mouthFrownLeft", "mouthFrownRight"),
                        brow_down=_max("browDownLeft", "browDownRight"),
                        cheek_squint=_max("cheekSquintLeft", "cheekSquintRight"),
                        eye_look_down=_min("eyeLookDownLeft", "eyeLookDownRight"),
                        eye_blink_left=blend.get("eyeBlinkLeft"),
                        eye_blink_right=blend.get("eyeBlinkRight"))
            from .models.expression import expression_score
            item["expression"] = expression_score(item)
            from .models.subject_measurements import measure_face
            item.update(measure_face(rgb, pts, left_points, right_points, item["face_region"], yaw, pitch))
            from .models.face_parsing import FaceParser
            if self._parser is None:
                self._parser = FaceParser()
            if parse:
                self._parser.analyze(rgb, item)
            if blink_scores:
                item["left_blink_score"], item["right_blink_score"] = reversed(blink_scores)
            if item["eye_gaze"] == "CAMERA" and min(
                blend.get("eyeLookDownLeft", 0), blend.get("eyeLookDownRight", 0)
            ) >= .65:
                item["eye_gaze"] = "DOWN"
            item["eye_gaze_measured"] = item["eye_gaze"]
            if any(item["visibility"].get(side) != "CLEAR" for side in ("left_eye", "right_eye")):
                item["eye_gaze"] = "UNKNOWN"
        return item, face_box, blur

    def _face_hits(self, data):
        """Bound YuNet crop calls and make one full-frame pass for missed people."""
        import mediapipe as mp
        from .models.face_locator import FaceLocator
        from .models.spatial_group import _overlap, _valid_box
        height, width = data.shape[:2]
        if self._locator is None:
            self._locator = FaceLocator(score_threshold=LOCATOR_SCORE)
        boxes = [list(b) for b in self._locator.locate(data) if _valid_box(b) and b[2]*width >= MIN_FACE_PX]
        boxes = sorted(boxes, key=lambda b: (-b[2]*b[3], b[0], b[1]))[:12]
        def extract(result, k, pts):
            blend = ({c.category_name: float(c.score) for c in result.face_blendshapes[k]}
                     if result.face_blendshapes and k < len(result.face_blendshapes) else {})
            matrix = (np.asarray(result.facial_transformation_matrixes[k]).reshape(4,4)
                      if result.facial_transformation_matrixes and k < len(result.facial_transformation_matrixes) else None)
            return pts, blend, matrix
        def box_for(pts):
            x0 = max(0., min(p[0] for p in pts)/width)
            y0 = max(0., min(p[1] for p in pts)/height)
            x1 = min(1., max(p[0] for p in pts)/width)
            y1 = min(1., max(p[1] for p in pts)/height)
            return [x0,y0,x1-x0,y1-y0]
        def same(a,b):
            # Reject containment of unrelated very different-sized regions.
            return (_valid_box(a) and _valid_box(b) and _overlap(a,b) >= .65
                    and .45 <= (a[2]*a[3])/(b[2]*b[3]) <= 2.22)
        hits, missing = [], []
        measured_boxes = []
        def add(hit):
            if not hit[0]:
                return
            region = box_for(hit[0])
            if _valid_box(region) and not any(same(region, prev) for prev in measured_boxes):
                hits.append(hit)
                measured_boxes.append(region)
        for box in boxes:
            if any(same(box,prev) for prev in measured_boxes):
                continue
            left, top, side = square_crop(box,width,height)
            crop = extract_square(data,left,top,side)
            from .diagnostics.timing import measure_call
            result = measure_call("FACE_LANDMARKER",self._detector.detect,mp.Image(image_format=mp.ImageFormat.SRGB,data=crop))
            sets = [[(float(p.x),float(p.y)) for p in lm] for lm in result.face_landmarks]
            k = pick_center(sets)
            if k is None:
                missing.append(box)
            else:
                add(extract(result,k,to_frame(sets[k],left,top,side)))
        from .diagnostics.timing import measure_call
        result = measure_call("FACE_LANDMARKER",self._detector.detect,mp.Image(image_format=mp.ImageFormat.SRGB,data=data))
        for k,lm in enumerate(result.face_landmarks):
            add(extract(result,k,[(float(p.x*width),float(p.y*height)) for p in lm]))
        missing = [b for b in missing if not any(same(b,prev) for prev in measured_boxes)]
        return hits, missing

    def _analyze_v3(self, data, rgb, width, height):
        from .models.pilot_assets import REFERENCE_FILES
        hits, missing = self._face_hits(data)
        if not hits and not missing:
            return {"eye_status": "NO_FACE", "issues": [], "face_count": 0, "face_regions": [],
                    "schema_version": "face-observations-v1", "face_observations": []}
        observations, regions, face_scores = [], [], []
        # The hair/occlusion parser costs ~70 ms per face: bound it to the 4 largest faces.
        widths = [max(p[0] for p in pts) - min(p[0] for p in pts) for pts, _, _ in hits]
        parsed = set(sorted(range(len(hits)), key=lambda n: -widths[n])[:4])
        for i, (pts, blend, matrix) in enumerate(hits):
            item, region, blur = self._measure_one(i, pts, blend, matrix, rgb, True, i in parsed)
            observations.append(item)
            if region is not None:
                regions.append(region)
            if blur is not None:
                face_scores.append(blur)
        for j, box in enumerate(missing, start=len(hits)):
            observations.append({"face_id": f"face-{j}", "face_region": box, "eye_status": "UNKNOWN",
                                 "validity": "UNKNOWN", "face_width_px": round(box[2] * width),
                                 "face_area_px": round(box[2] * width) * round(box[3] * height),
                                 "measurement": "DETECTION_ONLY"})
            regions.append(tuple(box))
        for item in observations:
            item["significance"] = "SUBJECT"
        from .models.face_observations import classify_face_observations
        classified = classify_face_observations(observations, self.settings)
        result = {**classified, "face_count": len(observations), "face_regions": regions,
                  "normalized_face_blur": face_scores, "schema_version": "face-observations-v1",
                  "face_observations": observations, "model_provider": "CPU",
                  "locator_sha256": REFERENCE_FILES["yunet"][1]}
        if missing:
            result["diagnostics"] = ["FACES_LOCATED_WITHOUT_EYE_LANDMARKS"]
        if self._parser is not None:
            result["parser_status"] = self._parser.status
        return result

    def analyze(self, rgb: np.ndarray) -> dict:
        result = self._analyze(rgb)
        if self.settings.workflow_version >= 3:
            result["provider_health"] = {
                "face": "OK" if self.available and self._detector is not None and not self.error else "FACE_INFERENCE_FAILED",
                "blink": (self._blink_failure or ("OK" if self._session is not None else "BLINK_UNAVAILABLE")),
                "yunet": (getattr(self._locator, "failure", None) or "OK") if self._locator is not None else "YUNET_UNAVAILABLE",
                "parser": ("OK" if getattr(self._parser, "status", None) == "READY"
                           else getattr(self._parser, "status", "NOT_APPLICABLE")),
            }
        return result

    def _analyze(self, rgb: np.ndarray) -> dict:
        """Return observed per-photo evidence; missing model is never zero score."""
        if not self.available:
            return {"eye_status": "UNAVAILABLE", "issues": [], "face_count": 0, "face_regions": [],
                    "diagnostics": ["MODEL_PROVIDER_UNAVAILABLE"]}
        self._ensure()
        if not self.available or self._detector is None:
            return {"eye_status": "UNAVAILABLE", "issues": [], "face_count": 0, "face_regions": [],
                    "diagnostics": ["MODEL_PROVIDER_UNAVAILABLE"]}
        try:
            import mediapipe as mp
            data = np.ascontiguousarray(rgb, dtype=np.uint8)
            height, width = data.shape[:2]
            v3 = getattr(self.settings, "workflow_version", 2) >= 3
            if v3:
                return self._analyze_v3(data, rgb, width, height)
            result = self._detector.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=data))
            if not result.face_landmarks:
                from .models.face_locator import FaceLocator
                from .models.pilot_assets import REFERENCE_FILES
                if self._locator is None:
                    self._locator = FaceLocator()
                boxes = self._locator.locate(data)
                if boxes:
                    items = [{"face_id": f"face-{i}", "face_region": box, "eye_status": "UNKNOWN",
                              "validity": "UNKNOWN", "face_width_px": round(box[2] * width),
                              "measurement": "DETECTION_ONLY"} for i, box in enumerate(boxes)]
                    return {"eye_status": "UNKNOWN", "issues": [], "face_count": len(boxes),
                            "face_regions": boxes, "face_observations": items,
                            "schema_version": "face-observations-v1", "model_provider": "CPU",
                            "locator_sha256": REFERENCE_FILES["yunet"][1],
                            "diagnostics": ["FACES_LOCATED_WITHOUT_EYE_LANDMARKS"]}
                return {"eye_status": "NO_FACE", "issues": [],
                        "face_count": 0, "face_regions": [],
                        "schema_version": "face-observations-v1",
                        "face_observations": []}
            face_scores = []
            regions = []
            observations = []
            for i, landmarks in enumerate(result.face_landmarks):
                pts = [(float(p.x * width), float(p.y * height)) for p in landmarks]
                blend = ({cat.category_name: float(cat.score) for cat in result.face_blendshapes[i]}
                         if result.face_blendshapes and i < len(result.face_blendshapes) else {})
                matrix = (np.asarray(result.facial_transformation_matrixes[i]).reshape(4, 4)
                          if result.facial_transformation_matrixes and i < len(result.facial_transformation_matrixes) else None)
                item, region, blur = self._measure_one(i, pts, blend, matrix, rgb, v3)
                observations.append(item)
                if region is not None:
                    regions.append(region)
                if blur is not None:
                    face_scores.append(blur)
            largest = max(item["face_area_px"] for item in observations)
            for item in observations:
                item["significance"] = (
                    "BACKGROUND" if not v3 and item["face_area_px"] < largest * 0.20 else "SUBJECT"
                )
            from .models.face_observations import classify_face_observations
            classified = classify_face_observations(observations, self.settings)
            return {**classified,
                    "face_count": len(result.face_landmarks),
                    "face_regions": regions,
                    "normalized_face_blur": face_scores,
                    "schema_version": "face-observations-v1",
                    "face_observations": observations,
                    "model_provider": "CPU",
                    **({"parser_status": self._parser.status} if self._parser is not None else {})}
        except Exception as exc:
            self.error = f"{type(exc).__name__}:{exc}"
            logger.warning("Face analysis failed: %s", exc)
            return {"eye_status": "UNKNOWN", "issues": [], "face_count": 0,
                    "face_regions": [], "diagnostics": [f"FACE_MODEL_ERROR:{type(exc).__name__}"]}

    def close(self):
        if self._detector is not None:
            self._detector.close()
            self._detector = None
        self._session = None
