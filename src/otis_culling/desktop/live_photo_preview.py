"""One bounded, source-verified live preview job; no source work runs on Qt."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from threading import Event

from PySide6.QtCore import QThread

from ..engine import PhotoAnalysis
from ..media.thumbnail_service import ThumbnailService
from ..sources.fingerprints import FingerprintCancelled


class LivePhotoPreviewWorker(QThread):
    """Publish immutable result fields only after the native thread has exited."""

    def __init__(self, record: PhotoAnalysis, request_id: int, scope: tuple, parent=None, *, size: int = 512):
        super().__init__(parent)
        self.size = size if size in (256, 400, 512, 1600) else 512
        self.record = replace(
            record, asset=replace(record.asset),
            source_fingerprints=deepcopy(record.source_fingerprints),
        )
        self.request_id = request_id
        self.scope = scope
        self.fresh: bool | None = None
        self.png: bytes | None = None
        self.diagnostic: str | None = None
        self._cancelled = Event()

    def cancel(self):
        self._cancelled.set()
        self.requestInterruption()

    def is_cancelled(self) -> bool:
        return self._cancelled.is_set() or self.isInterruptionRequested()

    def run(self):
        if self.is_cancelled():
            return
        try:
            result = ThumbnailService().get_verified(self.record, size=self.size, cancel=self)
            if not self.is_cancelled():
                self.fresh = result.diagnostic != "SOURCE_STALE"
                self.png = result.png
                self.diagnostic = result.diagnostic
        except FingerprintCancelled:
            self._cancelled.set()
        except (OSError, ValueError) as exc:
            self.diagnostic = "LIVE_PREVIEW_UNAVAILABLE:" + type(exc).__name__
