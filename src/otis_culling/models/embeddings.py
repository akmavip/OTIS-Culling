"""CPU embeddings for ambiguous pairs in the versioned OTIS group pilot."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

from ..domain.contracts import Diagnostic
from ..diagnostics.timing import timed
from .manifest import verify_model_manifest
from .pilot_assets import REFERENCE_FILES, group_mode, pilot_path, verified_pilot_file

# OTIS compares four spatial DINO regions. The version identifies the resize,
# normalization, pooling and local PCA layout in persisted measurements.
VERSION = "otis-rgb224-box-spatial2x2-v1"
CONFIG = {
    "dino": ((.485, .456, .406), (.229, .224, .225), "last_hidden_state"),
    "clip": ((.48145466, .4578275, .40821073), (.26862954, .26130258, .27577711), "image_embeds"),
}


def _unit(values):
    norm = np.linalg.norm(values, axis=-1, keepdims=True)
    if not np.isfinite(norm).all() or (norm < 1e-8).any():
        raise ValueError("MODEL_VECTOR_INVALID")
    return values / norm


class EmbeddingAdapter:
    def __init__(self, model_path: Path | None = None, kind="dino", pca_path=None):
        self.kind = kind
        self.model_path = model_path
        self.session = None
        self.pca = None
        self.failure = "MODEL_UNAVAILABLE"
        self.identity = None
        if model_path is None:
            return
        if verified_pilot_file(model_path, kind):
            digest = REFERENCE_FILES[kind][1]
        else:
            auth = verify_model_manifest(model_path)
            if not auth.approved:
                self.failure = auth.diagnostic
                return
            if auth.manifest.preprocess_version != VERSION or auth.manifest.model_id != kind:
                self.failure = "MODEL_PROFILE_MISMATCH"
                return
            digest = auth.manifest.sha256
        pca_id = "no-pca"
        if kind == "dino" and pca_path is not None:
            if not verified_pilot_file(pca_path, "pca"):
                self.failure = "MODEL_PCA_HASH_MISMATCH"
                return
            try:
                with np.load(pca_path, allow_pickle=False) as archive:
                    mu, w = archive["mu"], archive["w"]
                if mu.shape != (384,) or w.shape != (32, 384):
                    raise ValueError("PCA_SHAPE")
                self.pca = (mu.astype(np.float32), w.astype(np.float32))
                pca_id = REFERENCE_FILES["pca"][1]
            except (OSError, ValueError, KeyError):
                self.failure = "MODEL_PCA_INVALID"
                return
        self.identity = f"{kind}/{digest}/{VERSION}/{pca_id}"
        self.failure = None

    @timed("GROUP_EMBEDDING")
    def embed(self, image_rgb):
        if self.failure:
            return Diagnostic(self.failure, "Chưa có đặc trưng ảnh cho cặp này.")
        mean, std, output = CONFIG[self.kind]
        try:
            if self.session is None:
                import onnxruntime as ort
                options = ort.SessionOptions()
                options.intra_op_num_threads = 2
                from ..performance.session_factory import make_session
                self.session = make_session(str(self.model_path),self.kind,options)
                spec, = self.session.get_inputs()
                if spec.name != "pixel_values" or spec.type != "tensor(float)" or len(spec.shape) != 4:
                    raise ValueError("MODEL_INPUT_SCHEMA")
            frame = Image.fromarray(image_rgb).convert("RGB").resize((224, 224), Image.Resampling.BOX)
            rgb = np.asarray(frame, dtype=np.float32) / 255.0
            rgb = (rgb - np.asarray(mean, np.float32)) / np.asarray(std, np.float32)
            x = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None])
            from ..diagnostics.timing import measure_call
            y, = measure_call("DINO_INFERENCE" if self.kind=="dino" else "CLIP_INFERENCE",self.session.run,[output],{"pixel_values":x})
            if self.kind == "dino":
                if y.shape != (1, 257, 384):
                    raise ValueError("MODEL_OUTPUT_SCHEMA")
                grid = _unit(y[0, 1:]).reshape(2, 8, 2, 8, 384).mean(axis=(1, 3))
                if self.pca is not None:
                    mu, w = self.pca
                    grid = (grid - mu) @ w.T
                return _unit(grid.reshape(4, -1)).ravel()
            if y.shape != (1, 512):
                raise ValueError("MODEL_OUTPUT_SCHEMA")
            return _unit(y[0])
        except Exception as exc:
            self.failure = f"MODEL_EMBEDDING_FAILED:{type(exc).__name__}"
            return Diagnostic(self.failure, "Không đọc được đặc trưng ảnh của model.")


def _similar(left, right, kind):
    a, b = np.asarray(left, np.float32), np.asarray(right, np.float32)
    if a.ndim != 1 or a.shape != b.shape or not np.isfinite(a).all() or not np.isfinite(b).all():
        return False
    if kind == "clip":
        return a.size == 512 and float(a @ b) >= .94
    if a.size not in (128, 1536):
        return False
    scores = (a.reshape(4, -1) * b.reshape(4, -1)).sum(axis=1)
    return scores.min() >= .80 and scores.mean() >= .90


def saved_pair(a, b):
    left = a.quality_evidence.get("group_embedding", {})
    right = b.quality_evidence.get("group_embedding", {})
    profile = a.quality_evidence.get("group_embedding_profile", [])
    if (not left or profile != b.quality_evidence.get("group_embedding_profile")
            or set(profile) != set(left) or set(left) != set(right) or len(left) > 2):
        return False
    for key, values in left.items():
        kind, _, _ = key.partition("/")
        if kind not in CONFIG or not _similar(values, right[key], kind):
            return False
    return any(key.startswith("dino/") for key in left)


class CandidateVerifier:
    def __init__(self, adapters, *, store=None, should_cancel=None, read_vectors=True):
        self.adapters = adapters
        self.store = store
        self.should_cancel = should_cancel
        self.read_vectors = read_vectors

    @classmethod
    def configured(cls, *, store=None, should_cancel=None, cached_only=False, read_vectors=True):
        mode = group_mode()
        if mode not in ("dino", "dino-clip"):
            return None
        kinds = ["dino", "clip"] if mode == "dino-clip" else ["dino"]
        verifier = None

        def verify(a, b):
            nonlocal verifier
            if verifier is None:
                adapters = [EmbeddingAdapter(pilot_path(k), k, pilot_path("pca") if k == "dino" else None)
                            for k in kinds]
                verifier = cls(adapters, store=store, should_cancel=should_cancel, read_vectors=read_vectors)
            if cached_only:
                profile = [model.identity for model in verifier.adapters]
                return (all(profile) and a.quality_evidence.get("group_embedding_profile") == profile
                        and saved_pair(a, b))
            return verifier(a, b)
        return verify

    def _vector(self, rec, model):
        if self.should_cancel and self.should_cancel():
            return None
        digest = rec.source_fingerprints.get(str(rec.asset.path), {}).get("sha256")
        evidence = rec.quality_evidence.setdefault("group_embedding", {})
        if model.identity and model.identity in evidence:
            return evidence[model.identity]
        code = model.failure
        if code is None:
            cached = self.store.get_vector(digest, model.identity) if self.read_vectors and self.store and digest else None
            from ..diagnostics import timing
            timing.mark("GROUP_VECTOR_LOOKUP", kind=model.kind, hit=cached is not None)
            if cached is None:
                try:
                    png = rec.thumbnail_png
                    if not png:
                        from ..analysis import load_rgb
                        from ..engine import _make_thumbnail
                        from ..workflows.reclassification_evidence import verified_source_preview
                        ok, png = verified_source_preview(rec, lambda _: _make_thumbnail(load_rgb(rec.asset.path)),
                                                          should_cancel=self.should_cancel)
                        if not ok or not png:
                            raise ValueError("SOURCE_PREVIEW_UNAVAILABLE")
                    with Image.open(BytesIO(png)) as im:
                        result = model.embed(np.array(im.convert("RGB")))
                    if isinstance(result, Diagnostic):
                        code = result.code
                    else:
                        cached = result.tolist()
                        if self.store and digest:
                            self.store.put_vector(digest, model.identity, cached)
                except (OSError, ValueError, MemoryError):
                    code = "EMBEDDING_IMAGE_UNAVAILABLE"
            if cached is not None:
                evidence[model.identity] = cached
                return cached
        if code and code.startswith("MODEL_"):
            rec.quality_evidence.setdefault("embedding_health", {})[model.kind] = code
        if code and code not in rec.diagnostics:
            rec.diagnostics.append(code)
        return None

    def __call__(self, a, b):
        profile = [model.identity for model in self.adapters]
        for record in (a, b):
            if record.quality_evidence.get("group_embedding_profile") != profile:
                record.quality_evidence.pop("group_embedding", None)
                record.quality_evidence["group_embedding_profile"] = profile
        for model in self.adapters:
            left = self._vector(a, model)
            if left is None:
                return False
            right = self._vector(b, model)
            if right is None or not _similar(left, right, model.kind):
                return False
        return bool(self.adapters)
