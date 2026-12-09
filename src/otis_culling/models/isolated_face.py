"""One bounded spawned process owns native face inference and its lifetime."""
from __future__ import annotations

from dataclasses import asdict
import multiprocessing
import os
from multiprocessing import shared_memory
from pathlib import Path
import time
from typing import Callable

import numpy as np

from ..core import CullingSettings
from .manifest import verify_model_manifest
from .pilot_assets import blink_signature


def _serve_face(connection, face_path: str, blink_path: str | None, settings: dict):
    """Only this child imports and initializes the native MediaPipe runtime."""
    analyzer = None
    try:
        authorization = verify_model_manifest(Path(face_path))
        if not authorization.approved:
            connection.send(("error", authorization.diagnostic))
            return
        from ..face import LocalFaceAnalyzer
        blink = Path(blink_path) if blink_path else None
        identity = blink_signature(blink)
        analyzer = LocalFaceAnalyzer(
            Path(face_path), blink if identity else None,
            CullingSettings(**settings),
        )
        analyzer._ensure()
        if not analyzer.available:
            connection.send(("error", "MODEL_PROVIDER_UNAVAILABLE"))
            return
        connection.send(("ready", None))
        while True:
            message = connection.recv()
            if message[0] == "close":
                return
            _, name, shape = message[:3]
            fields=message[3] if len(message)==4 else {}
            segment = shared_memory.SharedMemory(name=name)
            try:
                frame = np.ndarray(tuple(shape), dtype=np.uint8, buffer=segment.buf)
                if fields:
                    from ..diagnostics import timing
                    with timing.scoped_fields(**fields):
                        result=timing.measure_call("FACE_CHILD_REQUEST",analyzer.analyze,frame)
                else:
                    result = analyzer.analyze(frame)
                result["model_provider"] = "CPU"
                result["worker_pid"] = os.getpid()
                result["model_sha256"] = authorization.manifest.sha256
                result["preprocess_version"] = authorization.manifest.preprocess_version
                if identity and any(
                    item.get("blink_score") is not None for item in result.get("face_observations", ())
                ):
                    result["blink_model_sha256"], result["blink_preprocess_version"] = identity
                connection.send(("result", result))
                del frame
            finally:
                segment.close()
    except (EOFError, BrokenPipeError, OSError):
        pass
    except Exception:
        try:
            connection.send(("error", "MODEL_WORKER_EXCEPTION"))
        except (OSError, EOFError):
            pass
    finally:
        if analyzer is not None:
            analyzer.close()
        connection.close()


def _serve_face_logged(connection, face_path, blink_path, settings, log):
    from ..diagnostics.timing import run_log
    with run_log(log):
        _serve_face(connection,face_path,blink_path,settings)


class IsolatedFaceAnalyzer:
    """Review-only provider whose native crash, hang or cancel cannot kill Qt."""

    review_only = True

    def __init__(
        self, landmarker_path: Path | None, blinkcnn_path: Path | None = None,
        settings: CullingSettings | None = None, *,
        should_cancel: Callable[[], bool] | None = None,
        startup_timeout_s: float = 30.0, inference_timeout_s: float = 15.0,
    ):
        self.landmarker_path = Path(landmarker_path) if landmarker_path else None
        self.blinkcnn_path = Path(blinkcnn_path) if blinkcnn_path else None
        self.settings = settings or CullingSettings()
        self.should_cancel = should_cancel
        self.startup_timeout_s = max(0.01, float(startup_timeout_s))
        self.inference_timeout_s = max(0.01, float(inference_timeout_s))
        self._process = None
        self._connection = None
        self._failure = None
        self._closed = False
        authorization = (verify_model_manifest(self.landmarker_path)
                         if self.landmarker_path else None)
        self.available = bool(authorization and authorization.approved)
        self.model_diagnostic = (
            "MODEL_PROVIDER_UNCALIBRATED_REVIEW_ONLY" if self.available else
            authorization.diagnostic if authorization else "MODEL_UNAVAILABLE"
        )
        if self.blinkcnn_path and blink_signature(self.blinkcnn_path) is None:
            self.blinkcnn_path = None

    @property
    def worker_pid(self):
        return self._process.pid if self._process is not None else None

    @staticmethod
    def _unknown(code: str, unavailable: bool = False):
        return {
            "eye_status": "UNAVAILABLE" if unavailable else "UNKNOWN",
            "issues": [], "face_count": 0, "face_regions": [],
            "diagnostics": [code],
        }

    def _receive(self, timeout_s: float):
        deadline = time.monotonic() + timeout_s
        while True:
            if self.should_cancel is not None and self.should_cancel():
                raise RuntimeError("MODEL_WORKER_CANCELLED")
            if self._connection.poll(0.05):
                try:
                    return self._connection.recv()
                except (EOFError, OSError):
                    raise RuntimeError("MODEL_WORKER_TERMINATED") from None
            if not self._process.is_alive():
                raise RuntimeError("MODEL_WORKER_TERMINATED")
            if time.monotonic() >= deadline:
                raise RuntimeError("MODEL_WORKER_TIMEOUT")

    def _start(self):
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe(duplex=True)
        self._connection = parent
        from ..diagnostics.timing import current_log_path
        log=current_log_path()
        args=(child,str(self.landmarker_path),str(self.blinkcnn_path) if self.blinkcnn_path else None,asdict(self.settings))
        # Separate files prevent interleaving two processes' JSONL writes.
        self._process = context.Process(
            target=_serve_face_logged if log else _serve_face,
            args=args+(str(Path(log).with_suffix(".face.jsonl")),) if log else args,
            daemon=True,
        )
        try:
            self._process.start()
        finally:
            child.close()
        kind, value = self._receive(self.startup_timeout_s)
        if kind != "ready":
            raise RuntimeError(str(value or "MODEL_PROVIDER_UNAVAILABLE"))

    def analyze(self, rgb: np.ndarray) -> dict:
        if self._closed:
            return self._unknown("MODEL_WORKER_CLOSED")
        if self._failure:
            return self._unknown(self._failure)
        if not self.available:
            return self._unknown(self.model_diagnostic, unavailable=True)
        frame = np.asarray(rgb)
        if (frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3
                or not frame.size or frame.nbytes > 64 * 1024 * 1024):
            raise ValueError("INVALID_RGB_FRAME")
        segment = None
        try:
            if self.should_cancel is not None and self.should_cancel():
                raise RuntimeError("MODEL_WORKER_CANCELLED")
            if self._process is None:
                self._start()
            elif not self._process.is_alive():
                raise RuntimeError("MODEL_WORKER_TERMINATED")
            segment = shared_memory.SharedMemory(create=True, size=frame.nbytes)
            target = np.ndarray(frame.shape, dtype=np.uint8, buffer=segment.buf)
            target[:] = frame
            del target
            # Send only bounded metadata. Large RGB bytes cannot block a pipe
            # when a native provider becomes unresponsive.
            from ..diagnostics import timing
            fields=timing.correlation()
            if fields:
                from uuid import uuid4
                fields["request_id"]=uuid4().hex
                with timing.scoped_fields(**fields):
                    self._connection.send(("analyze",segment.name,frame.shape,fields))
                    kind,result=timing.measure_call("FACE_PARENT_REQUEST",self._receive,self.inference_timeout_s)
            else:
                self._connection.send(("analyze", segment.name, frame.shape))
                kind, result = self._receive(self.inference_timeout_s)
            if kind != "result":
                raise RuntimeError(str(result or "MODEL_WORKER_EXCEPTION"))
            return result
        except (RuntimeError, OSError, EOFError) as exc:
            code = str(exc) if isinstance(exc, RuntimeError) else "MODEL_WORKER_TERMINATED"
            self._failure = code
            # Cancellation can let a responsive child finish its current frame
            # and close the native provider. Faults still terminate promptly.
            self._stop(force=code != "MODEL_WORKER_CANCELLED")
            return self._unknown(code)
        finally:
            if segment is not None:
                segment.close()
                segment.unlink()

    def _stop(self, force: bool = False):
        process, connection = self._process, self._connection
        if connection is not None:
            if process is not None and process.is_alive() and not force:
                try:
                    connection.send(("close",))
                except (OSError, EOFError):
                    pass
            # Release a child blocked sending an in-flight reply before joining.
            # The child handles BrokenPipe/EOF and closes its native provider.
            # analyze() retains the shared frame until this process is reaped.
            connection.close()
        if process is not None:
            if process.is_alive() and not force:
                # Measured native teardown exceeds 0.5 s even for an idle model.
                # Give cooperative cleanup a bounded grace; hung workers still
                # take the terminate/kill fallback below.
                process.join(timeout=2.0)
            if process.is_alive():
                process.terminate()
                process.join(timeout=1.0)
            if process.is_alive():
                process.kill()
                process.join(timeout=1.0)
        self._process = None
        self._connection = None

    def close(self):
        self._stop()
        self._closed = True
