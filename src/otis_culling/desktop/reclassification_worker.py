"""Cancellable evidence validation for the settings dialog's commit boundary."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

from PySide6.QtCore import Qt, QThread, Signal, Slot

from ..sources.fingerprints import FingerprintCancelled
from ..storage.observation_cache import SAVED_MEASUREMENT_SIGNATURE
from ..workflows.cancel import CancelToken
from ..workflows.reclassification_evidence import build_reclassification_contexts
from ..workflows.reclassify import CachedReclassifier


def _snapshot_record(record):
    # Published measurement values are read-only. Copy their outer containers
    # here; CachedReclassifier owns its deep copy on the worker thread.
    return replace(
        record,
        asset=replace(record.asset),
        decision=replace(
            record.decision,
            issues=record.decision.issues.copy(),
            reason_codes=record.decision.reason_codes.copy(),
        ),
        face_regions=record.face_regions.copy(),
        diagnostics=record.diagnostics.copy(),
        source_fingerprints=record.source_fingerprints.copy(),
        face_evidence=record.face_evidence.copy(),
        quality_evidence=record.quality_evidence.copy(),
    )


class ReclassificationWorker(QThread):
    completed = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, records, *, settings=None, model_paths=None,
                 require_current_evidence=False, source_scope=None, identity_cache_path=None, parent=None):
        super().__init__(parent)
        self._records = tuple(_snapshot_record(record) for record in records)
        self._settings = deepcopy(settings)
        self._model_paths = tuple(model_paths) if model_paths is not None else None
        self._require_current_evidence = require_current_evidence
        self._source_scope = source_scope
        self._identity_cache_path = identity_cache_path
        self.cancel_token = CancelToken()
        self.contexts = None
        self.updated_records = None
        self.error = None
        self.evidence_unavailable = False
        self.finished.connect(self._publish_outcome, Qt.ConnectionType.QueuedConnection)

    def cancel(self):
        self.requestInterruption()

    def requestInterruption(self):
        # Keep cancellation after Qt resets its native flag on thread exit.
        self.cancel_token.cancel()
        super().requestInterruption()

    def is_cancelled(self):
        return self.cancel_token.is_cancelled() or self.isInterruptionRequested()

    def run(self):
        try:
            if self.is_cancelled():
                return
            if self._model_paths is None:
                from ..face import default_model_paths
                face_path, blink_path = default_model_paths()
            else:
                face_path, blink_path = self._model_paths
            self.contexts = build_reclassification_contexts(
                self._records, face_path=face_path, blink_path=blink_path,
                should_cancel=self.is_cancelled,
            )
            if self._require_current_evidence and not self.is_cancelled():
                self._check_current_evidence()
            if (self._source_scope is not None or self._require_current_evidence) and not self.is_cancelled():
                if self._source_scope is None or not self._source_scope.matches(self._records, cancel=self):
                    self.evidence_unavailable = True
                    raise ValueError("Ảnh nguồn hoặc tập tin đi kèm đã thay đổi hoặc không thể kiểm tra.")
            if self._settings is not None and not self.is_cancelled():
                self.updated_records = CachedReclassifier().reclassify(
                    self._records, self._settings, contexts=self.contexts, should_cancel=self.is_cancelled,
                    identity_cache_path=self._identity_cache_path
                )
        except FingerprintCancelled:
            self.cancel_token.cancel()
        except Exception as exc:
            self.error = str(exc)
        finally:
            # Some Qt callers can invoke the base method directly.
            if self.isInterruptionRequested():
                self.cancel_token.cancel()
            self._records = ()
            self._settings = None

    def _check_current_evidence(self):
        for record in self._records:
            variant = record.quality_evidence.get("variant_observation", {})
            pose_was_measured = variant.get("status") == "MEASURED" or bool(variant.get("people"))
            unsigned_pose = (record.workflow_version == 3 and pose_was_measured
                             and SAVED_MEASUREMENT_SIGNATURE not in record.quality_evidence)
            if (not self.contexts[record.asset.asset_id].matches(record) or unsigned_pose
                    or "METRICS_CACHE_STALE_REANALYZE" in record.diagnostics):
                self.evidence_unavailable = True
                raise ValueError("Phép đo đã lưu không còn khớp với ảnh nguồn hoặc mô hình.")
        from ..models.health import blocking_problems, check_model_health, runtime_problems

        health = check_model_health(self._settings, probe=False)
        if blocking_problems(health) or runtime_problems(self._records, health):
            self.evidence_unavailable = True
            raise ValueError("Thiếu dữ liệu hợp lệ từ mô hình bắt buộc.")

    @Slot()
    def _publish_outcome(self):
        if self.is_cancelled():
            self.contexts = None
            self.updated_records = None
            self.error = None
            self.cancelled.emit()
        elif self.error is not None:
            self.failed.emit(self.error)
        elif self.contexts is not None:
            self.completed.emit(self.contexts)
