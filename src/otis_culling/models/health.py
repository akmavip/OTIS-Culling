"""Strict V5 model preflight and runtime health; no decision-policy authority."""
from __future__ import annotations

from hashlib import file_digest
from pathlib import Path
import os

from . import bundled, face_parsing, pilot_assets, variant_landmarks
from .installed import model_directory
from .manifest import verify_model_manifest


def _selected_paths(cpu_fallback=False):
    from ..face import default_model_paths
    face, blink = default_model_paths()
    if cpu_fallback:
        return bundled.bundled_face_candidate(), pilot_assets.pilot_path("blink")
    face = face or Path(os.environ.get("OTIS_CULLING_FACE_LANDMARKER") or bundled.bundled_face_candidate())
    blink = blink or Path(os.environ.get("OTIS_CULLING_BLINKCNN") or pilot_assets.pilot_path("blink"))
    return face, blink

def _hash_entry(name, path, expected, required, *, auth=None):
    path = Path(path)
    entry = dict(name=name, path=str(path), sha256=None, required=bool(required),
                 provider=None, status="MISSING", reason="model file missing")
    try:
        path.stat()
        if not path.is_file():
            entry.update(status="UNREADABLE", reason="not a regular model file")
            return entry
        with path.open("rb") as stream:
            entry["sha256"] = file_digest(stream, "sha256").hexdigest()
    except FileNotFoundError:
        return entry
    except OSError as exc:
        entry.update(status="UNREADABLE", reason=f"{type(exc).__name__}: {exc}")
        return entry
    if expected is None or entry["sha256"] != expected:
        entry.update(status="CORRUPT", reason="unapproved or mismatched SHA-256")
        return entry
    if auth and not auth():
        entry.update(status="CORRUPT", reason="model manifest/license not approved")
        return entry
    entry.update(status="OK", reason="hash verified; native probe not run")
    return entry


def _probe_model(name, path, settings):
    """Use the same adapters/inputs as production, never a real photo."""
    import numpy as np
    rgb = np.zeros((128, 128, 3), dtype=np.uint8)
    if name == "face":
        from .isolated_face import IsolatedFaceAnalyzer
        analyzer = IsolatedFaceAnalyzer(path, None, settings)
        try:
            evidence = analyzer.analyze(rgb)
            if evidence.get("eye_status") != "NO_FACE" and not evidence.get("face_observations"):
                raise RuntimeError(str(evidence.get("diagnostics") or "FACE_PROBE_FAILED"))
            if not evidence.get("model_provider"):
                raise RuntimeError("FACE_PROVIDER_UNCONFIRMED")
            return evidence["model_provider"]
        finally:
            analyzer.close()
    if name == "blink":
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        from ..performance.session_factory import make_session
        session = make_session(str(path),"blink",options)
        spec, = session.get_inputs()
        out = session.run(None, {spec.name: np.zeros((1, 1, 3, 64, 64), np.float32)})
        if np.asarray(out[0]).size != 1 or not np.isfinite(out[0]).all():
            raise ValueError("BLINK_OUTPUT_SCHEMA")
        return ",".join(session.get_providers())
    if name == "yunet":
        from .face_locator import FaceLocator
        locator = FaceLocator()
        if locator.model is None:
            raise RuntimeError("YUNET_LOAD_FAILED")
        locator.locate(rgb)
        if locator.failure:
            raise RuntimeError(locator.failure)
        return "OpenCV CPU"
    if name in ("pose", "hand"):
        analyzer = variant_landmarks.VariantAnalyzer()
        try:
            if analyzer.problem or analyzer.pose is None or analyzer.hand is None:
                raise RuntimeError(analyzer.problem or "VARIANT_LOAD_FAILED")
            task = analyzer.pose if name == "pose" else analyzer.hand
            task.detect(analyzer.image(rgb))
            return "MediaPipe CPU"
        finally:
            analyzer.close()
    if name == "pca":
        with np.load(path, allow_pickle=False) as data:
            if (data["mu"].shape != (384,) or data["w"].shape != (32,384)
                    or not np.isfinite(data["mu"]).all() or not np.isfinite(data["w"]).all()):
                raise ValueError("PCA_SCHEMA")
        return "NumPy CPU"
    if name in ("dino", "clip"):
        from .embeddings import EmbeddingAdapter
        from ..domain.contracts import Diagnostic
        adapter = EmbeddingAdapter(path, name, pilot_assets.pilot_path("pca") if name == "dino" else None)
        result = adapter.embed(rgb)
        if isinstance(result, Diagnostic) or adapter.session is None:
            raise RuntimeError(getattr(result, "code", "EMBEDDING_PROBE_FAILED"))
        if not np.isfinite(result).all():
            raise ValueError("EMBEDDING_NONFINITE")
        return ",".join(adapter.session.get_providers())
    if name == "parser":
        parser = face_parsing.FaceParser(path)
        if parser.session is None:
            raise RuntimeError(parser.status)
        result = parser.session.run(["Identity"], {"input_29": np.zeros((1,256,256,3), np.float32)})
        if not np.isfinite(result[0]).all():
            raise ValueError("PARSER_NONFINITE")
        return ",".join(parser.session.get_providers())
    raise ValueError(f"unknown model {name}")


def check_model_health(settings, *, probe=True, cpu_fallback=False, should_cancel=None):
    """Return exact asset bytes and native probe status. Missing DINO is not mode off."""
    v3 = settings.workflow_version >= 3
    group = pilot_assets.configured_group_mode()
    group_required = v3 and settings.duplicate_sensitivity > 0
    face, blink = _selected_paths(cpu_fallback)
    face_auth = verify_model_manifest(face)
    face_expected = (bundled.FACE_SHA256 if face == bundled.bundled_face_candidate()
                     else face_auth.manifest.sha256.lower() if face_auth.approved else None)
    entries = [_hash_entry("face", face, face_expected, v3,
                           auth=lambda: (bundled.bundled_face_model() is not None
                                         if face == bundled.bundled_face_candidate() else face_auth.approved))]
    for name, (file, expected) in pilot_assets.REFERENCE_FILES.items():
        path = blink if name == "blink" else model_directory() / file
        if name == "blink" and path != pilot_assets.pilot_path(name):
            identity = pilot_assets.blink_signature(path)
            expected = identity[0] if identity else None
        required = (v3 and (name == "yunet" or name == "blink" and not cpu_fallback) or
                    group_required and ((name in ("dino", "pca") and group in ("dino","dino-clip"))
                                        or name == "clip" and group == "dino-clip"))
        entries.append(_hash_entry(name, path, expected, required))
    for name, file in (("pose", "pose_landmarker_lite.task"), ("hand", "hand_landmarker.task")):
        entries.append(_hash_entry(name, model_directory()/file, variant_landmarks.MODELS[file], v3))
    entries.append(_hash_entry("parser", face_parsing.model_path(), face_parsing.MODEL_SHA256, False))
    if group_required and group not in ("off", "dino", "dino-clip"):
        entries.append(dict(name="group_mode", path="", sha256=None, required=True, provider=None,
                            status="LOAD_FAILED", reason=f"unsupported group mode {group}"))
    if probe:
        for entry in entries:
            if should_cancel and should_cancel():
                raise RuntimeError("MODEL_PREFLIGHT_CANCELLED")
            # Optional parser is actually used in V3; optional disabled CLIP is not.
            if entry["status"] == "OK" and (entry["required"] or (v3 and entry["name"] == "parser")):
                try:
                    entry["provider"] = _probe_model(entry["name"], Path(entry["path"]), settings)
                    if not entry["provider"]:
                        raise RuntimeError("provider not identified")
                    entry["reason"] = "hash and native synthetic probe verified"
                except Exception as exc:
                    entry.update(status="LOAD_FAILED", reason=f"{type(exc).__name__}: {exc}")
    return entries


def blocking_problems(entries):
    return [e for e in entries if e.get("required") and e.get("status") != "OK"]


def worker_health_provider(settings, *, cpu_fallback=False, should_cancel=None):
    """Injectable only in unit fixtures; production never accepts env bypass."""
    return check_model_health(settings, cpu_fallback=cpu_fallback, should_cancel=should_cancel) if settings.workflow_version >= 3 else []


def runtime_problems(records, entries):
    """Actual inference failures after a successful preflight still block completion."""
    required = {e["name"] for e in entries if e.get("required")}
    if not required:
        return []
    result = []
    def add(name, reason, record):
        if name in required:
            result.append(dict(name=name, reason=reason, asset_id=getattr(getattr(record,"asset",None),"asset_id",None)))
    for record in records:
        face = record.face_evidence or {}
        quality = record.quality_evidence or {}
        if record.status != "OK":
            continue
        for name, state in face.get("provider_health", {}).items():
            if state != "OK" and state != "NOT_APPLICABLE":
                add(name, state, record)
        for name, failure in quality.get("embedding_health", {}).items():
            add(name, failure, record)
        diagnostics = set(record.diagnostics) | set(face.get("diagnostics", ()))
        for code in diagnostics:
            if code.startswith(("FACE_MODEL_ERROR","MODEL_WORKER_","MODEL_PROVIDER_UNAVAILABLE","MODEL_UNAVAILABLE",
                                "MODEL_MANIFEST_","MODEL_HASH_MISMATCH","MODEL_LICENSE_")):
                add("face", code, record)
            if code.startswith(("VARIANT_MODEL_UNAVAILABLE", "VARIANT_EVIDENCE_FAILED")):
                add("pose", code, record)
                add("hand", code, record)
            if code.startswith(("MODEL_EMBEDDING_FAILED","MODEL_PCA_","MODEL_PROFILE_MISMATCH","MODEL_HASH_MISMATCH")):
                add("dino", code, record)
                add("clip", code, record)
        if face.get("eye_status") == "UNAVAILABLE":
            add("face", "FACE_INFERENCE_UNAVAILABLE", record)
        obs = quality.get("variant_observation", {})
        if obs.get("status") == "UNAVAILABLE":
            add("pose", obs.get("diagnostic", "VARIANT_UNAVAILABLE"), record)
            add("hand", obs.get("diagnostic", "VARIANT_UNAVAILABLE"), record)
    return result


def identity_problems(before, after):
    current = {e["name"]: e for e in after}
    result = []
    for entry in before:
        if not entry["required"]:
            continue
        now = current.get(entry["name"], {})
        if now.get("status") != "OK" or any(now.get(k) != entry[k] for k in ("path","sha256")):
            result.append(dict(name=entry["name"], reason="MODEL_IDENTITY_CHANGED", asset_id=None))
    return result


def validate_health_receipt(entries, manifest):
    """QA Standard is pinned to DINO/PCA, no optional-model downgrade."""
    if not isinstance(entries, list):
        return False
    names = {"face","blink","yunet","pose","hand","dino","pca","clip","parser"}
    mandatory = names - {"clip","parser"}
    try:
        if len(entries) != len(names) or {e["name"] for e in entries} != names:
            return False
        if {e["name"] for e in entries if e["required"]} != mandatory:
            return False
        known = {os.path.normcase(str(Path(m["path"]).resolve())):m["sha256"] for m in manifest}
        for e in entries:
            expected = known.get(os.path.normcase(str(Path(e["path"]).resolve())))
            if expected is None or e["sha256"] != expected:
                return False
            if e["required"] and (e["status"] != "OK" or not e.get("provider")):
                return False
        return True
    except (KeyError, TypeError, ValueError, OSError):
        return False
