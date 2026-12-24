"""Runnable PySide6 desktop mini photo culling application.

Stage-1 build: source preview, deterministic duplicate grouping, manual
review and original-style photo-card display. No destructive file transfers.
"""
from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import replace
import sys
import time
from hashlib import sha1
from pathlib import Path
from threading import Semaphore
from PySide6.QtCore import Qt, QThread, QTimer, Signal, Slot, QDir, QSize, QItemSelectionModel, QEventLoop
from PySide6.QtGui import QPixmap, QImage, QFont, QFontDatabase, QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout, QFormLayout,
    QLabel, QPushButton, QLineEdit, QFileDialog, QProgressBar, QComboBox,
    QFrame, QScrollArea, QDialog, QMessageBox, QSlider, QSpinBox, QCheckBox,
    QTreeView, QFileSystemModel, QSplitter, QButtonGroup
)

from . import APP_NAME, __version__
from .core import CullingSettings, PhotoAsset, PhotoDecision, needs_review, record_outcome
from .domain.contracts import SourceRoot, SourceRoots, SourceMode
from .sources.scanner import SourceScanner, ScanOptions
from .sources.compat import to_legacy_assets
from .sources.fingerprints import FingerprintCancelled
from .analysis import scan_folder, UnsupportedRawPreview
from .engine import PhotoAnalysis, analyze_folder
from .photo_grid import PhotoGrid, PhotoListModel
from .media.thumbnail_service import ThumbnailService
from .workflows.cancel import CancelToken
from .desktop.review_controller import ReviewHistory
from .desktop.switch_control import SwitchControl
from .desktop.progress_page import LiveProgressController, ProgressCadence, measurement_text, percent_text, progress_value
from .desktop.history_load_worker import HistoryLoadWorker, HistoryThumbnailWorker
from .workflows.events import ActivePipelineClock, RunPhase
from .storage.session_catalog import SessionCatalog
from .storage.transactions import atomic_write


_FONT_READY = False


def ensure_windows_fonts():
    """Use already installed Windows fonts, never redistribute font files."""
    global _FONT_READY
    if _FONT_READY:
        return
    for path in (r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\tahoma.ttf"):
        if Path(path).is_file():
            QFontDatabase.addApplicationFont(path)
    app = QApplication.instance()
    if app is not None:
        app.setFont(QFont("Segoe UI", 10))
    _FONT_READY = True


class SessionStore:
    """Local manual decision history; never writes inside the customer image tree."""

    def __init__(self, data_dir: Path | None = None, *, workflow_version: int = 2):
        if data_dir is None:
            base = Path(os.getenv("LOCALAPPDATA", str(Path.home())))
            data_dir = base / "OTIS_CULLING"
        self.root = Path(data_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        from .storage.workflow_catalog import manual_mirror_for_workflow
        self.path = manual_mirror_for_workflow(self.root, workflow_version)
        self.settings_path = self.root / "settings.json"
        self.connection: sqlite3.Connection | None = None
        self.data: dict[str, bool] = {}
        if self.path.exists():
            try:
                obj = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(obj, dict):
                    self.data = {str(k): bool(v) for k, v in obj.items()}
            except (ValueError, OSError):
                self.data = {}  # warn in diagnostics, never erase source photos

    def bind_settings(self, db: sqlite3.Connection):
        db.execute("CREATE TABLE IF NOT EXISTS ui_settings (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")
        self.connection = db
        # Preserve old JSON as a migration source, never overwrite it on failed migration.
        with atomic_write(db):
            if not db.execute("SELECT 1 FROM ui_settings WHERE id=1").fetchone():
                if not self.save_settings(self.load_settings()):
                    raise OSError("SETTINGS_MIGRATION_FAILED")

    def _settings_payload(self):
        row = (self.connection.execute("SELECT payload FROM ui_settings WHERE id=1").fetchone()
               if self.connection is not None else None)
        if row is not None:
            return json.loads(row[0])
        if self.settings_path.is_file():
            return json.loads(self.settings_path.read_text(encoding="utf-8"))
        return {}

    def load_settings(self) -> CullingSettings:
        try:
            from .domain.settings import validate_settings
            normalized = validate_settings(self._settings_payload())
            values = {name: getattr(normalized, name)
                      for name in CullingSettings.__dataclass_fields__
                      if hasattr(normalized, name)}
            return CullingSettings(**values)
        except (OSError, ValueError, TypeError, KeyError):
            return CullingSettings()

    def save_settings(self, settings: CullingSettings) -> bool:
        from .domain.settings import validate_settings, serialize_settings
        try:
            raw = serialize_settings(validate_settings(self._settings_payload()))
        except (OSError, ValueError, TypeError, KeyError):
            raw = serialize_settings(validate_settings({}))
        for name in CullingSettings.__dataclass_fields__:
            value = getattr(settings, name)
            raw[name] = str(value) if isinstance(value, Path) else value
        normalized = validate_settings(raw)
        payload = serialize_settings(normalized)
        if self.connection is not None:
            try:
                self.connection.execute(
                    "INSERT INTO ui_settings(id,payload) VALUES(1,?) "
                    "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                    (json.dumps(payload, ensure_ascii=False),)
                )
            except sqlite3.Error:
                return False
            return True
        temp = self.settings_path.with_suffix(".tmp")
        try:
            with temp.open("w", encoding="utf-8") as stream:
                json.dump(payload, stream, indent=2, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.settings_path)
            return True
        except OSError:
            return False
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

    def load_override(self, asset_id: str) -> bool | None:
        history = getattr(self, "review_history", None)
        if history is not None:
            return history.current_override(asset_id)
        return self.data.get(asset_id)

    def save_override(self, asset_id: str, value: bool | None):
        self.save_overrides({asset_id: value})

    def save_overrides(self, changes: dict[str, bool | None]):
        updated = dict(self.data)
        for asset_id, value in changes.items():
            if value is None:
                updated.pop(asset_id, None)
            else:
                updated[asset_id] = bool(value)
        self.data = updated
        self.mirror_warning = None
        temp = self.path.with_suffix(".tmp")
        try:
            with temp.open("w", encoding="utf-8") as stream:
                json.dump(updated, stream, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.path)
        except OSError as exc:
            # SQLite review events are committed before the optional legacy
            # JSON mirror; never roll back a user's durable decision for this.
            # record a visible diagnostic and reconstruct the mirror later.
            self.mirror_warning = f"LEGACY_JSON_MIRROR_FAILED:{type(exc).__name__}"
            return False
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        return True


def _decode_source_card(asset, service, cancel):
    record = PhotoAnalysis(asset=asset, decision=PhotoDecision(asset.asset_id), status="PENDING")
    try:
        size = 400 if asset.media_type == "RAW" else 256
        preview = service.get(asset, size=size, cancel=cancel)
        if preview.png is None:
            diagnostic = preview.diagnostic or "THUMBNAIL_UNAVAILABLE"
            if diagnostic.startswith("RAW_"):
                raise UnsupportedRawPreview(diagnostic)
            raise OSError(diagnostic)
        record.thumbnail_png = preview.png
    except UnsupportedRawPreview as exc:
        record.status = "UNSUPPORTED"
        record.decision.issues.add("RAW_UNSUPPORTED")
        record.diagnostics.append(str(exc))
    except Exception as exc:
        record.status = "UNREADABLE"
        record.decision.issues.add("UNREADABLE")
        record.decision.auto_keep = False
        record.diagnostics.append(str(exc))
    return record


class SourceCardWorker(QThread):
    def __init__(self, asset, generation, service):
        # A host can delete a window even after its close event was ignored.
        # Keep the native thread alive until its own completion in that case.
        application = QApplication.instance()
        super().__init__(application)
        application.aboutToQuit.connect(self.stop_and_wait)
        self.asset = asset
        self.generation = generation
        self.service = service
        self.record = None

    def is_cancelled(self):
        return self.isInterruptionRequested()

    @Slot()
    def stop_and_wait(self):
        self.requestInterruption()
        self.wait()

    def run(self):
        if not self.is_cancelled():
            self.record = _decode_source_card(self.asset, self.service, self)


class PreviewWorker(QThread):
    scanned = Signal(int, object)
    photo = Signal(object)
    completed = Signal(int)
    failed = Signal(str)

    def __init__(
        self, folder: Path | None, source_mode: str = "JPG_PLUS_RAW",
        raw_folder: Path | None = None, parent=None, *, recursive: bool = True
    ):
        super().__init__(parent)
        self.folder = folder
        self.source_mode = source_mode
        self.raw_folder = raw_folder
        self.recursive = recursive
        self.generation = None
        self.scanned_assets: list[PhotoAsset] = []
        self.scan_diagnostics: list[str] = []
        self.thumbnails = ThumbnailService()
        self._completed_count = None
        self._failure_message = None
        self.finished.connect(self._publish_outcome, Qt.ConnectionType.QueuedConnection)

    @Slot()
    def _publish_outcome(self):
        if self.isInterruptionRequested():
            return
        if self._failure_message is not None:
            self.failed.emit(self._failure_message)
        elif self._completed_count is not None:
            self.completed.emit(self._completed_count)

    @staticmethod
    def _root_id(folder: Path, kind: str) -> str:
        return sha1((kind + "|" + str(folder).casefold()).encode("utf-8")).hexdigest()[:20]

    def is_cancelled(self) -> bool:
        return self.isInterruptionRequested()

    def run(self):
        try:
            if self.raw_folder is None:
                assets = scan_folder(
                    self.folder, mode=self.source_mode, recursive=self.recursive,
                    diagnostics=self.scan_diagnostics,
                )
            else:
                roots = SourceRoots(
                    jpg_root=(SourceRoot(self._root_id(self.folder, "JPG"), self.folder, "JPG")
                              if self.folder is not None else None),
                    raw_root=SourceRoot(self._root_id(self.raw_folder, "RAW"), self.raw_folder, "RAW"),
                    mode=SourceMode(self.source_mode),
                )
                report = SourceScanner().scan(
                    roots, ScanOptions(recursive=self.recursive), cancel=self
                )
                self.scan_diagnostics.extend(report.diagnostics)
                assets = to_legacy_assets(report, roots)
            self.scanned_assets = list(assets)
            if self.isInterruptionRequested():
                return
            if self.generation is not None:
                self.scanned.emit(self.generation, self.scanned_assets)
                self._completed_count = len(assets)
                return
            for asset in assets:
                if self.isInterruptionRequested():
                    return
                record = _decode_source_card(asset, self.thumbnails, self)
                self.photo.emit(record)
            if not self.isInterruptionRequested():
                self._completed_count = len(assets)
        except Exception as exc:
            self._failure_message = str(exc)


class HistoryPreviewWorker(QThread):
    """Restore previews only when their complete saved source family still matches."""
    photo = Signal(str, bytes)
    stale = Signal(str)
    unavailable = Signal(str)

    def __init__(self, records: list[PhotoAnalysis], parent=None):
        super().__init__(parent)
        self.records = records
        self.thumbnails = ThumbnailService()

    def is_cancelled(self) -> bool:
        return self.isInterruptionRequested()

    def run(self):
        for record in self.records:
            if self.isInterruptionRequested():
                return
            try:
                result = self.thumbnails.get_verified(record, cancel=self)
            except FingerprintCancelled:
                return
            if self.isInterruptionRequested():
                return
            if result.diagnostic == "SOURCE_STALE":
                self.stale.emit(record.asset.asset_id)
            elif result.png:
                self.photo.emit(record.asset.asset_id, result.png)
            else:
                self.unavailable.emit(record.asset.asset_id)


class SavedEvidenceUnavailable(ValueError):
    """The current run needs fresh analysis instead of reclassification."""


class AnalysisWorker(QThread):
    found = Signal(int)
    manifest = Signal(object, object)
    progress = Signal(int, int)
    grouping = Signal(int, int)
    photo = Signal(object)
    groups = Signal(object)
    sample = Signal(object)
    phase_changed = Signal(str)
    remaining_origin = Signal(str)
    discovery_complete = Signal(object)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self, folder: Path, settings: CullingSettings,
        assets_override: list[PhotoAsset] | None = None, parent=None
    ):
        super().__init__(parent)
        self.folder = folder
        from copy import deepcopy
        self.settings = deepcopy(settings)
        self.assets_override = assets_override
        self._delivery_slots = Semaphore(4)
        if self.settings.workflow_version >= 3 and assets_override is None:
            self.photo.connect(self._release_delivery, Qt.ConnectionType.QueuedConnection)
            self.groups.connect(self._release_delivery, Qt.ConnectionType.QueuedConnection)
            self.sample.connect(self._release_delivery, Qt.ConnectionType.QueuedConnection)
        self.source_roots = None
        self.checkpoint_path = None
        self.resume_cached = False
        self.force_cold = False
        self.fresh_cache_token = None
        self.cpu_fallback = False
        self.strategy = None
        self.model_health_provider = None
        self.model_health = []
        self.runtime_model_problems = []
        self.run_generation = None
        self._outcome_emitted = False
        self.cancel_token = CancelToken()
        self.progress_clock = ActivePipelineClock()
        self._completed_results = None
        self._failure_message = None
        self.finished.connect(self._publish_outcome, Qt.ConnectionType.QueuedConnection)

    @Slot()
    def _publish_outcome(self):
        # Release all worker-owned photo payloads even when cancellation
        # suppresses its queued terminal event.
        results, failure = self._completed_results, self._failure_message
        from .diagnostics import timing
        timing.mark("PUBLISH", interrupted=self.isInterruptionRequested(), cancelled=self.cancel_token.is_cancelled(),
                    emitted=self._outcome_emitted, has_results=results is not None)
        self._completed_results = None
        self._failure_message = None
        self.assets_override = None
        if (self.isInterruptionRequested() or self.cancel_token.is_cancelled()
                or self._outcome_emitted):
            return
        if failure is None and results is None:
            return
        self._outcome_emitted = True
        if failure is not None:
            self.failed.emit(failure)
        elif results is not None:
            self.completed.emit(results)

    @property
    def is_paused(self) -> bool:
        return self.cancel_token.is_paused

    def pause(self):
        self.cancel_token.pause()

    def resume(self):
        self.cancel_token.resume()

    @Slot(object)
    def _release_delivery(self, _):
        self._delivery_slots.release()

    def _deliver(self, signal, payload):
        while not self.should_cancel():
            if self._delivery_slots.acquire(timeout=.05):
                signal.emit(payload)
                return

    def _cancel_requested(self) -> bool:
        return self.isInterruptionRequested() or self.cancel_token.is_cancelled()

    def should_cancel(self) -> bool:
        if self._cancel_requested():
            return True
        if self.cancel_token.is_paused:
            with self.progress_clock.waiting():
                return not self.cancel_token.wait_if_paused()
        return False

    def run(self):
        from .diagnostics import timing
        from .otis_profiles import delivery_enabled
        from uuid import uuid4
        log = None
        self.trace_path = None
        self.trace_id = None
        if self.checkpoint_path is not None and delivery_enabled(self.settings):
            try:
                folder = self.checkpoint_path.parent / "diagnostics"
                folder.mkdir(parents=True, exist_ok=True)
                self.trace_id = uuid4().hex
                log = folder / ("v9-"+self.trace_id+".jsonl")
                self.trace_path = log
            except OSError:
                pass
        # V11: performance/auto is a run-scoped strategy, not a saved Gu setting.
        # Provider selection remains CPU until a model decision-equivalence gate passes.
        try:
            trace = None
            if (self.settings.decision_policy or {}).get("delivery_selector_version") in (3,4):
                from .diagnostics.shoot_trace_v3 import RunTraceV3
                trace = RunTraceV3(self.trace_id,self.run_generation,log,selector_version=self.settings.decision_policy["delivery_selector_version"])
            with timing.run_log(log), timing.run_shoot_trace(trace), self.progress_clock.participant():
                timing.mark("ANALYSIS_START", workflow=self.settings.workflow_version,
                            source_mode=self.settings.source_mode,
                            trace_id=self.trace_id, generation=self.run_generation,
                            selector_version=(self.settings.decision_policy or {}).get("delivery_selector_version", 1),
                            **timing.build_identity(),
                            force_cold=self.force_cold, resume_cached=self.resume_cached,
                            cpu_fallback=self.cpu_fallback, fresh=bool(self.fresh_cache_token),
                            **({"selector_revision":"V10" if (self.settings.decision_policy or {}).get("delivery_selector_version")==4 else "R3","performance_auto":bool(self.strategy and self.strategy.auto),
                                "policy_sha256":__import__("hashlib").sha256(json.dumps(
                                    self.settings.decision_policy,sort_keys=True,separators=(",",":")).encode()).hexdigest()}
                               if trace is not None else {}))
                if trace is not None:
                    trace.resource_sample("START")
                try:
                    if self.strategy and self.strategy.auto:
                        try:
                            from .performance.perf_probe import probe
                            hardware=probe()
                            timing.mark("V11_HARDWARE_PROBE",**hardware)
                            if self.checkpoint_path is not None and not self._cancel_requested():
                                from .performance.gpu_service import calibrate_once
                                profile=calibrate_once(hardware,self.checkpoint_path.parent/"perf-profile.json",
                                                       cancel=self._cancel_requested)
                                timing.mark("V11_GPU_CALIBRATION",**profile,production_provider="CPUExecutionProvider")
                        except Exception as exc:
                            timing.mark("V11_HARDWARE_PROBE_FAILED",reason=type(exc).__name__)
                    self._run_analysis()
                except Exception as exc:
                    self._completed_results = None
                    self._failure_message = f"ANALYSIS_WORKER_FAILED:{type(exc).__name__}:{exc}"
                finally:
                    timing.mark("ANALYSIS_END", trace_id=self.trace_id,
                                generation=self.run_generation,
                                success=self._completed_results is not None)
                    if trace is not None:
                        trace.resource_sample("END")
                        trace.summary()
        except Exception as exc:
            # Preserve the worker's ordinary terminal signal contract even if
            # startup/diagnostics/context cleanup itself fails.
            self._completed_results = None
            self._failure_message = f"ANALYSIS_START_FAILED:{type(exc).__name__}:{exc}"

    def _run_analysis(self):
        analyzer = None
        checkpoint = None
        raw_signature = None
        try:
            # The bounded child process owns native inference. Both parent and
            # child verify the model manifest before loading external weights.
            from .face import default_model_paths
            from .models.isolated_face import IsolatedFaceAnalyzer
            face_path, blink_path = default_model_paths()
            from .models.manifest import verify_model_manifest
            def signature(path):
                authorization = verify_model_manifest(path) if path else None
                if authorization and authorization.approved:
                    manifest = authorization.manifest
                    return manifest.sha256 + ":" + manifest.preprocess_version
                return "unavailable:" + str(path or "")
            # Retry preserves valid per-photo evidence from the configured
            # providers. The fallback identity remains in each new observation.
            from .models.pilot_assets import blink_signature, pilot_path, verified_pilot_file, REFERENCE_FILES
            locator = REFERENCE_FILES["yunet"][1] if verified_pilot_file(pilot_path("yunet"), "yunet") else None
            face_identity = signature(face_path)
            blink_identity = blink_signature(blink_path)
            provider_id = json.dumps((face_identity, blink_identity, locator))
            if self.cpu_fallback:
                from .models.bundled import bundled_face_model
                face_path, blink_path = bundled_face_model(), None
                if face_path is None:
                    raise RuntimeError("CPU_FALLBACK_UNAVAILABLE: không có mô hình CPU đã xác minh")
            # The analysis worker owns the preflight phase and all native
            # resources. No discovery, checkpoint or image inference starts
            # until the required models have passed.
            from .models.health import (worker_health_provider, blocking_problems, runtime_problems,
                                        check_model_health, identity_problems)
            provider = self.model_health_provider or worker_health_provider
            self.model_health = provider(self.settings, cpu_fallback=self.cpu_fallback,
                                         should_cancel=self.should_cancel)
            from .diagnostics import timing
            trace=timing.current_shoot_trace()
            if trace is not None:
                trace.model_health(self.model_health)
            failures = blocking_problems(self.model_health)
            if failures:
                raise RuntimeError("MODEL_HEALTH_BLOCKED:" + json.dumps(failures, ensure_ascii=False))
            if self.should_cancel():
                return
            if self.checkpoint_path is not None:
                from .storage.analysis_checkpoints import AnalysisCheckpointStore
                from .storage.observation_cache import SAVED_MEASUREMENT_SIGNATURE, production_measurement_signature

                roots = self.source_roots or (self.folder, None)
                raw_signature = (
                    production_measurement_signature(self.model_health, face_identity=face_identity,
                                                     blink_identity=blink_identity)
                    if self.settings.workflow_version == 3 and not self.cpu_fallback else None
                )
                checkpoint = AnalysisCheckpointStore(
                    self.checkpoint_path, *roots, self.settings, provider_id,
                    measurement_signature=raw_signature, defer_observations=raw_signature is not None)
            analyzer = IsolatedFaceAnalyzer(
                face_path, blink_path, self.settings,
                # Its native child can still be measuring. Cooperatively pause
                # at the pipeline gates once that measurement has returned.
                should_cancel=self._cancel_requested,
            )
            self.phase_changed.emit(RunPhase.SCANNING)
            cold = (self.force_cold or checkpoint is None
                    or (not self.resume_cached and not checkpoint.raw_observations_configured))
            self.remaining_origin.emit("INFERENCE" if cold else "UNKNOWN")
            callbacks = dict(
                on_progress=self.progress.emit,
                on_photo=lambda record, i, n: self.photo.emit(record),
                should_cancel=self.should_cancel, face_analyzer=analyzer,
                checkpoint_store=checkpoint, resume_cached=self.resume_cached, force_cold=self.force_cold,
                on_live_groups=self.groups.emit, on_group_progress=self.grouping.emit,
                on_sample=self.sample.emit, on_phase=self.phase_changed.emit,
            )
            if self.settings.workflow_version >= 3 and self.assets_override is None:
                from .workflows.stream_analysis import analyze_stream, source_roots
                roots = source_roots(*self.source_roots, self.settings.source_mode)
                callbacks["on_photo"] = lambda r, i, n: self._deliver(self.photo, r)
                callbacks["on_live_groups"] = lambda rows: self._deliver(self.groups, rows)
                callbacks["on_sample"] = lambda sample: self._deliver(self.sample, sample)
                on_discovery_complete = (
                    self.discovery_complete.emit if not (self.resume_cached or self.cpu_fallback) else None
                )
                results = analyze_stream(roots, self.settings, on_found=self.found.emit,
                                         on_manifest=self.manifest.emit, progress_clock=self.progress_clock,
                                         on_discovery_complete=on_discovery_complete,
                                         **({"strategy":self.strategy} if self.strategy is not None else {}), **callbacks)
            else:
                results = analyze_folder(self.folder, self.settings,
                                         assets_override=self.assets_override,
                                         active_time=self.progress_clock.now, **callbacks)
            self.runtime_model_problems = runtime_problems(results, self.model_health)
            if self.model_health and not self.should_cancel():
                current = check_model_health(self.settings, probe=False, cpu_fallback=self.cpu_fallback)
                self.runtime_model_problems.extend(identity_problems(self.model_health, current))
                if raw_signature is not None:
                    current_signature = production_measurement_signature(
                        current, face_identity=face_identity, blink_identity=blink_identity, require_probe=False,
                    )
                    if current_signature != raw_signature:
                        self.runtime_model_problems.append({"reason": "RAW_MEASUREMENT_IDENTITY_CHANGED"})
            if self.runtime_model_problems and not self.should_cancel():
                raise RuntimeError("MODEL_RUNTIME_FAILED:" + json.dumps(self.runtime_model_problems[:20], ensure_ascii=False))
            if not self.should_cancel():
                from .diagnostics import timing
                if raw_signature is not None:
                    from copy import deepcopy

                    try:
                        published = checkpoint.publish_observations(
                            should_cancel=lambda: self.isInterruptionRequested() or self.cancel_token.is_cancelled(),
                        )
                        timing.mark("RAW_OBSERVATIONS_POSTFLIGHT", published=published)
                    except sqlite3.Error as exc:
                        timing.mark("RAW_OBSERVATIONS_POSTFLIGHT", published=False, error=type(exc).__name__)
                    if self.should_cancel():
                        return
                    for result in results:
                        if result.status == "OK" and not result.asset.pair_conflict:
                            result.quality_evidence[SAVED_MEASUREMENT_SIGNATURE] = deepcopy(raw_signature)
                timing.mark("WORKER_RESULTS", photos=len(results))
                self._completed_results = results
        except Exception as exc:
            self._failure_message = str(exc)
        finally:
            if analyzer is not None:
                try:
                    analyzer.close()
                except Exception as exc:
                    self._completed_results = None
                    self._failure_message = f"MODEL_CLOSE_FAILED:{type(exc).__name__}"
            if checkpoint is not None:
                checkpoint.close()
            if getattr(self.settings, 'workflow_version', 2) >= 3:
                from .models.variant_landmarks import close_variant_worker
                close_variant_worker()


def _button(text: str, on_click=None, secondary=False):
    from .desktop.otis_shell import button
    return button(text, on_click, secondary)


class SettingsDialog(QDialog):
    """Edit a validated draft and commit it once through the caller's transaction."""

    _Switch = SwitchControl

    def __init__(self, settings: CullingSettings, parent=None, *, commit=None):
        from PySide6.QtWidgets import QDoubleSpinBox, QGridLayout, QRadioButton, QSizePolicy, QStackedWidget
        from .desktop.transfer_dialog import CULL_DIALOG_STYLE

        super().__init__(parent)
        self.setWindowTitle("Cài đặt lọc")
        self.setMinimumWidth(590)
        self.resize(780, 700)
        self.setStyleSheet(CULL_DIALOG_STYLE)
        self.settings = settings
        self._commit = commit
        self._filling = True
        self.source_root = getattr(parent, "source_folder", None) or getattr(parent, "raw_folder", None)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        title = QLabel("Cài đặt lọc")
        title.setObjectName("dialogTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(title)
        self.scroll = QScrollArea(self)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("dialogBody")
        grid = QGridLayout(body)
        grid.setContentsMargins(26, 18, 26, 20)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(13)
        grid.setColumnStretch(1, 1)

        def section(text):
            heading = QLabel(text)
            heading.setObjectName("sectionTitle")
            grid.addWidget(heading, grid.rowCount(), 0, 1, 2)

        def field(text, widget, visible_label=True):
            row = grid.rowCount()
            label = QLabel(text)
            label.setBuddy(widget)
            label.setWordWrap(True)
            label.setMinimumWidth(150)
            grid.addWidget(label, row, 0)
            grid.addWidget(widget, row, 1)
            if visible_label:
                widget.setAccessibleName(text)

        def horizontal():
            container = QWidget()
            line = QHBoxLayout(container)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(6)
            return container, line

        def button(text, slot=None):
            item = QPushButton(text)
            item.setAutoDefault(False)
            if slot:
                item.clicked.connect(slot)
            return item

        section("Ảnh lỗi")
        ordinary = [(0, "Tắt"), (33, "Nhẹ"), (67, "Vừa"), (100, "Mạnh")]
        duplicate = [(0, "Tắt"), (25, "Nhẹ"), (50, "Vừa"), (75, "Mạnh"), (100, "Rất mạnh")]
        self.ranges = {}
        self._profile_controls = []
        for key, label, levels in (("blur", "Mờ / rung", ordinary), ("eye", "Nhắm mắt", ordinary),
                                   ("duplicate", "Ảnh trùng", duplicate)):
            container, line = horizontal()
            slider = QSlider(Qt.Orientation.Horizontal)
            setattr(self, key, slider)
            slider.setRange(0, 100)
            slider.setMinimumWidth(60)
            slider.setAccessibleName(label)
            line.addWidget(slider, 2)
            readout = QLabel()
            readout.setObjectName("rangeValue")
            readout.setMinimumWidth(25)
            readout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            readout.setAccessibleName(label + " · giá trị")
            line.addWidget(readout)
            preset_box, preset_line = horizontal()
            preset_box.setObjectName("presetBox")
            preset_line.setSpacing(1)
            preset_line.setContentsMargins(2, 2, 2, 2)
            line.addWidget(preset_box, 3)
            presets = {}
            for value, caption in levels:
                item = button(caption)
                item.setObjectName("preset")
                item.setCheckable(True)
                item.setAccessibleName(f"{label} · {caption} · {value}")
                item.clicked.connect(lambda _checked=False, s=slider, v=value, k=key:
                                     self._choose_preset(k, s, v))
                preset_line.addWidget(item, 1)
                presets[value] = item
            self.ranges[key] = (slider, readout, presets)
            slider.valueChanged.connect(lambda _value, k=key: self._show_range(k))
            field(label, container, False)
            self._profile_controls.append(container)

        self.eye_threshold = None
        if getattr(settings, "workflow_version", 2) >= 3:
            from .desktop.subject_controls import EyeThreshold
            records = getattr(getattr(parent, "model", None), "analyses", [])
            self.eye_threshold = EyeThreshold(settings, records, self.eye)
            field("Độ mở mắt tối thiểu", self.eye_threshold)
            self._profile_controls.append(self.eye_threshold)
        self.down_pose = QLabel()
        self.down_pose.setObjectName("pill")
        self.down_pose.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        field("Góc cúi xuống", self.down_pose)

        quota = QWidget()
        quota_layout = QGridLayout(quota)
        quota_layout.setContentsMargins(0, 0, 0, 0)
        quota_layout.setColumnStretch(1, 1)
        self.keep_policy = QComboBox(self)
        self.keep_policy.addItems(["PERCENT", "COUNT"])
        self.keep_policy.hide()
        self.count_choice = QRadioButton("Theo số ảnh")
        self.percent_choice = QRadioButton("Theo phần trăm")
        self.keep_count = QSpinBox()
        self.keep_count.setRange(1, 10)
        self.keep_count.setAccessibleName("Số ảnh giữ mỗi nhóm")
        self.keep_percent = QSpinBox()
        self.keep_percent.setRange(10, 100)
        self.keep_percent.setSingleStep(10)
        self.keep_percent.setSuffix(" %")
        self.keep_percent.setAccessibleName("Phần trăm ảnh giữ mỗi nhóm")
        for idx, (choice, spin, policy) in enumerate(((self.count_choice, self.keep_count, "COUNT"),
                                                      (self.percent_choice, self.keep_percent, "PERCENT"))):
            choice.clicked.connect(lambda _checked=False, p=policy: self.keep_policy.setCurrentText(p))
            quota_layout.addWidget(choice, idx, 0)
            spin.setMinimumWidth(74)
            quota_layout.addWidget(spin, idx, 2)
        self.keep_policy.currentTextChanged.connect(self._sync_selection)
        if settings.workflow_version >= 3:
            explanation = QLabel("Gu hiện tại chọn đại diện theo từng bộ ảnh.")
            explanation.setWordWrap(True)
            quota_layout.addWidget(explanation, 2, 0, 1, 3)
            self.count_choice.setEnabled(False)
            self.percent_choice.setEnabled(False)
        field("Số ảnh giữ mỗi nhóm trùng", quota, False)

        self.tilt = self._Switch()
        self.tilt_angle = QDoubleSpinBox()
        self.tilt_angle.setDecimals(1)
        self.tilt_angle.setSingleStep(0.5)
        self.tilt_angle.setRange(0.0, 90.0)
        self.tilt_angle.setSuffix(" °")
        self.tilt.toggled.connect(self.tilt_angle.setEnabled)
        self.dark_warning = self._Switch()
        self.tilt_angle.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.tilt_angle.setMaximumWidth(90)
        field("Tính lỗi lệch", self.tilt)
        if getattr(settings, "workflow_version", 2) >= 3:
            from .desktop.subject_controls import TiltTolerance
            self.tilt_tolerance = TiltTolerance(self.tilt_angle)
            self.tilt.toggled.connect(self.tilt_tolerance.setEnabled)
            self.tilt_tolerance.setEnabled(settings.tilt_enabled)
            field("Cho phép khung nghiêng", self.tilt_tolerance)
        else:
            field("Góc coi là nghiêng chủ ý", self.tilt_angle)
        field("Cảnh báo quá tối", self.dark_warning)
        self._profile_controls.extend((self.tilt, self.dark_warning))

        self._profile_note = QLabel("Đang lọc tiêu chuẩn. Bật Lọc theo gu để chỉnh các ngưỡng và học gu cá nhân.")
        self._profile_note.setWordWrap(True)
        self._profile_note.hide()
        grid.addWidget(self._profile_note, grid.rowCount(), 0, 1, 2)
        self._profile_controls_enabled = True

        section("Thư mục")
        self.target_box = QComboBox(self)
        self.target_box.addItems(["KEEP", "REJECT"])
        self._segments = []
        for label, combo, options in (
                ("Ảnh cần chuyển", self.target_box, (("KEEP", "Ảnh đạt sang thư mục mới"),
                                                    ("REJECT", "Ảnh bỏ ra riêng"))),):
            container, line = horizontal()
            group = QButtonGroup(container)
            group.setExclusive(True)
            for value, caption in options:
                item = button(caption)
                item.setCheckable(True)
                item.clicked.connect(lambda _checked=False, c=combo, v=value: c.setCurrentText(v))
                group.addButton(item)
                self._segments.append((combo, value, item))
                line.addWidget(item)
            line.addStretch()
            combo.hide()
            combo.currentTextChanged.connect(self._sync_selection)
            field(label, container, False)

        field("Thao tác", QLabel("Sao chép (COPY)"), False)
        self.templates = QStackedWidget()
        self.keep_folder = QLineEdit()
        self.reject_folder = QLineEdit()
        for edit, label in ((self.keep_folder, "Mẫu tên thư mục ảnh đạt"), (self.reject_folder, "Mẫu tên thư mục ảnh bỏ")):
            edit.setAccessibleName(label)
            edit.textChanged.connect(self._validate_draft)
            self.templates.addWidget(edit)
        field("Mẫu tên thư mục", self.templates, False)
        tools, line = horizontal()
        self.source_token = button("+ Tên gốc", lambda: self._insert_token("{tên gốc}"))
        self.date_token = button("+ Ngày", lambda: self._insert_token("{ngày}"))
        line.addWidget(self.source_token)
        line.addWidget(self.date_token)
        line.addStretch()
        grid.addWidget(tools, grid.rowCount(), 1)
        self.template_preview = QLabel()
        self.template_preview.setObjectName("muted")
        self.template_preview.setWordWrap(True)
        self.template_preview.setTextFormat(Qt.TextFormat.PlainText)
        grid.addWidget(self.template_preview, grid.rowCount(), 1)

        destination_row, line = horizontal()
        self.destination = QLineEdit()
        self.destination.setAccessibleName("Thư mục đích mặc định")
        self.destination.setPlaceholderText("Cùng cấp với thư mục nguồn")
        line.addWidget(self.destination, 1)
        self.browse_destination = button("Chọn…", self._choose_destination)
        self.clear_destination = button("Bỏ", self.destination.clear)
        self.clear_destination.setAccessibleName("Bỏ thư mục đích mặc định")
        line.addWidget(self.browse_destination)
        line.addWidget(self.clear_destination)
        field("Thư mục đích mặc định", destination_row, False)
        self.destination.textChanged.connect(self._validate_draft)

        self.recursive_scan = QCheckBox("Bao gồm thư mục con")
        self.recursive_scan.setAccessibleName("Bao gồm thư mục con khi quét ảnh")
        self.learn_preferences = QCheckBox("Lưu thống kê lựa chọn thủ công")
        field("Phạm vi quét nguồn", self.recursive_scan, False)
        field("Học gu cục bộ", self.learn_preferences, False)
        self.scroll.setWidget(body)
        outer.addWidget(self.scroll, 1)

        self.save_error = QLabel()
        self.save_error.setObjectName("formError")
        self.save_error.setTextFormat(Qt.TextFormat.PlainText)
        self.save_error.setWordWrap(True)
        outer.addWidget(self.save_error)
        footer = QWidget()
        footer.setObjectName("dialogFooter")
        footer_row = QHBoxLayout(footer)
        footer_row.setContentsMargins(22, 10, 22, 10)
        self.reset_button = button("Về mặc định", self.reset_to_defaults)
        footer_row.addWidget(self.reset_button)
        footer_row.addStretch()
        self.cancel_button = button("Hủy", self.reject)
        self.done_button = button("Xong", self.accept)
        self.done_button.setObjectName("primary")
        footer_row.addWidget(self.cancel_button)
        footer_row.addWidget(self.done_button)
        outer.addWidget(footer)
        self.keep_percent.valueChanged.connect(self._validate_draft)
        self._fill(settings)

    def set_profile_controls_enabled(self, enabled):
        self._profile_controls_enabled = bool(enabled)
        self._profile_note.setVisible(not enabled)
        for control in (*self._profile_controls, self.learn_preferences):
            control.setEnabled(enabled)
        self.tilt_angle.setEnabled(enabled and self.tilt.isChecked())
        if hasattr(self, "tilt_tolerance"):
            self.tilt_tolerance.setEnabled(self.tilt_angle.isEnabled())

    def _choose_preset(self, key, slider, value):
        slider.setValue(value)
        self._show_range(key)

    def _show_range(self, key):
        slider, readout, presets = self.ranges[key]
        readout.setText(str(slider.value()))
        for value, item in presets.items():
            item.setChecked(value == slider.value())

    def _sync_selection(self, *_args):
        if self._filling:
            return
        count = self.keep_policy.currentText() == "COUNT"
        self.count_choice.setChecked(count)
        self.percent_choice.setChecked(not count)
        self.keep_count.setEnabled(self.settings.workflow_version < 3 and count)
        self.keep_percent.setEnabled(self.settings.workflow_version < 3 and not count)
        for combo, value, item in self._segments:
            item.setChecked(combo.currentText() == value)
        self.templates.setCurrentWidget(self.keep_folder if self.target_box.currentText() == "KEEP" else self.reject_folder)
        self._validate_draft()

    def _insert_token(self, token):
        edit = self.templates.currentWidget()
        edit.insert(token)
        edit.setFocus()

    def _choose_destination(self):
        start = self.destination.text().strip() or str(self.source_root.parent if self.source_root else Path.home())
        directory = QFileDialog.getExistingDirectory(self, "Chọn thư mục đích mặc định", start)
        if directory:
            self.destination.setText(directory)

    def _preview_name(self, edit):
        from .desktop.transfer_dialog import render_output_name
        name = self.source_root.name if self.source_root else "Tên thư mục nguồn"
        return render_output_name(edit.text(), name)

    def _validate_draft(self, *_args):
        if self._filling:
            return
        error = ""
        try:
            selected = self._preview_name(self.templates.currentWidget())
            dest = self.destination.text().strip()
            base = Path(dest) if dest else (self.source_root.parent if self.source_root else None)
            self.template_preview.setText("Ví dụ · " + str(base / selected if base else selected))
        except ValueError:
            self.template_preview.clear()
        try:
            self.apply()
        except ValueError as exc:
            error = str(exc)
        self.clear_destination.setEnabled(bool(self.destination.text()))
        self.done_button.setEnabled(not error)
        self.save_error.setText(error)
        self.save_error.setVisible(bool(error))

    def accept(self):
        try:
            draft = self.apply()
            if self._commit is not None:
                self._commit(draft)
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.save_error.setText(f"Không thể lưu cài đặt. {exc}")
            self.save_error.show()
            return
        super().accept()

    def _fill(self, settings: CullingSettings):
        self._filling = True
        self.blur.setValue(settings.blur_sensitivity)
        self.eye.setValue(settings.eye_sensitivity)
        if self.eye_threshold is not None:
            self.eye_threshold.slider.setValue(round(100 * settings.minimum_eye_openness))
        self.duplicate.setValue(settings.duplicate_sensitivity)
        self.keep_policy.setCurrentText(settings.keep_policy)
        self.keep_percent.setValue(settings.keep_percent)
        self.keep_count.setValue(settings.keep_count)
        self.tilt.setChecked(settings.tilt_enabled)
        self.tilt_angle.setValue(settings.intentional_tilt_deg)
        self.tilt_angle.setEnabled(settings.tilt_enabled and self._profile_controls_enabled)
        if hasattr(self, "tilt_tolerance"):
            self.tilt_tolerance.setEnabled(self.tilt_angle.isEnabled())
        angle = getattr(settings, "down_pose_deg", 12)
        self.down_pose.setText(f"{angle:g}° · mặc định" if angle == 12 else f"{angle:g}°")
        self.dark_warning.setChecked(settings.dark_warning_enabled)
        self.recursive_scan.setChecked(settings.recursive_scan)
        self.learn_preferences.setChecked(settings.learn_preferences)
        self.destination.setText(str(settings.destination_root or ""))
        self.keep_folder.setText(settings.output_keep_template)
        self.reject_folder.setText(settings.output_reject_template)
        self.target_box.setCurrentText(settings.transfer_target)
        self._filling = False
        for key in self.ranges:
            self._show_range(key)
        self._sync_selection()

    def reset_to_defaults(self):
        self._fill(CullingSettings(workflow_version=self.settings.workflow_version))

    def apply(self):
        from .desktop.transfer_dialog import transfer_mode_for_new_job
        from .domain.settings import validate_settings
        destination = self.destination.text().strip()
        if destination and not Path(destination).is_absolute():
            raise ValueError("Hãy chọn đường dẫn đầy đủ cho thư mục đích.")
        for edit, group in ((self.keep_folder, "đạt"), (self.reject_folder, "bỏ")):
            try:
                self._preview_name(edit)
            except ValueError as exc:
                raise ValueError(f"Mẫu tên thư mục ảnh {group} cần chứa {{tên gốc}} và tạo được tên hợp lệ.") from exc
        if self.settings.workflow_version < 3 and self.keep_percent.value() % 10:
            raise ValueError("Phần trăm giữ mỗi nhóm phải chia hết cho 10.")
        thresholds = self._profile_controls_enabled
        values = dict(
            recursive_scan=self.recursive_scan.isChecked(),
            minimum_eye_openness=(self.eye_threshold.slider.value() / 100 if thresholds and self.eye_threshold is not None
                                  else self.settings.minimum_eye_openness),
            blur_sensitivity=self.blur.value() if thresholds else self.settings.blur_sensitivity,
            eye_sensitivity=self.eye.value() if thresholds else self.settings.eye_sensitivity,
            duplicate_sensitivity=self.duplicate.value() if thresholds else self.settings.duplicate_sensitivity,
            keep_policy=self.keep_policy.currentText() if self.settings.workflow_version < 3 else self.settings.keep_policy,
            keep_percent=self.keep_percent.value() if self.settings.workflow_version < 3 else self.settings.keep_percent,
            keep_count=self.keep_count.value() if self.settings.workflow_version < 3 else self.settings.keep_count,
            tilt_enabled=self.tilt.isChecked() if thresholds else self.settings.tilt_enabled,
            intentional_tilt_deg=self.tilt_angle.value() if thresholds else self.settings.intentional_tilt_deg,
            dark_warning_enabled=self.dark_warning.isChecked() if thresholds else self.settings.dark_warning_enabled,
            learn_preferences=self.learn_preferences.isChecked() if thresholds else self.settings.learn_preferences,
            destination_root=destination or None, output_keep_template=self.keep_folder.text(),
            output_reject_template=self.reject_folder.text(),
            transfer_mode=transfer_mode_for_new_job(self.settings.transfer_mode),
            transfer_target=self.target_box.currentText(),
        )
        normalized = validate_settings(values)
        return replace(self.settings, **{key: getattr(normalized, key) for key in values})


class MainWindow(QMainWindow):
    history_ready = Signal(str, int)

    def __init__(self, data_dir: Path | None = None, *, workflow_version: int = 2, model_health_provider=None):
        super().__init__()
        self._model_health_provider = model_health_provider
        ensure_windows_fonts()
        self.setWindowTitle(APP_NAME)
        self.resize(1440, 900)
        self.setMinimumSize(800, 680)
        self.session_store = SessionStore(data_dir, workflow_version=workflow_version)
        from .storage.workflow_catalog import catalog_for_workflow
        self.launch_workflow_version = workflow_version
        catalog_path = catalog_for_workflow(self.session_store.root, workflow_version)
        self.session_catalog = SessionCatalog(catalog_path)
        self.review_history = ReviewHistory(catalog_path, connection=self.session_catalog.connection)
        self.review_history.import_previous(self.session_store.root / "review_actions.db")
        self.session_store.bind_settings(self.session_catalog.connection)
        self.settings = replace(self.session_store.load_settings(), workflow_version=workflow_version)
        if workflow_version == 3:
            self.setWindowTitle(APP_NAME)
        self._active_catalog_run_id: str | None = None
        self.review_history.import_legacy(self.session_store.data)
        self.session_store.review_history = self.review_history
        self._review_history_closed = False
        self.model = PhotoListModel(self, related_order=workflow_version >= 3, strict_categories=workflow_version >= 3)
        self.live_progress = LiveProgressController()
        self._live_generation = 0
        self._live_run_id: str | None = None
        self.source_folder: Path | None = None
        self.raw_folder: Path | None = None
        self._preview_assets: list[PhotoAsset] = []
        self._scan_diagnostics: list[str] = []
        self._scan_retry_worker = None
        self._selected_jpg: Path | None = None
        self._selected_raw: Path | None = None
        self._found_count = 0
        self.preview_complete = False
        self.analysis_finished = False
        self.live_analyzed_count = 0
        self.last_error: str | None = None
        self._error_box: QMessageBox | None = None
        self._close_pending = False
        self._source_refresh_timer = QTimer(self)
        self._source_refresh_timer.setSingleShot(True)
        self._source_refresh_timer.setInterval(100)
        self._source_refresh_timer.timeout.connect(self._refresh_source_preview)
        self._shutdown_poll = QTimer(self)
        self._shutdown_poll.setInterval(50)
        self._shutdown_poll.timeout.connect(self._complete_shutdown_if_idle)
        self._live_render_timer = QTimer(self)
        self._live_render_timer.setSingleShot(True)
        self._live_render_timer.setInterval(50)
        self._live_render_timer.timeout.connect(self._render_live_updates)
        self._live_clock = time.monotonic
        self._progress_cadence = ProgressCadence(lambda: self._live_clock())
        self._reset_live_render()
        self._preview_worker: PreviewWorker | None = None
        self._card_worker = None
        self._card_generation = None
        self._analysis_worker: AnalysisWorker | None = None
        self._settings_worker = None
        self._history_preview_worker: HistoryPreviewWorker | HistoryThumbnailWorker | None = None
        self._live_preview_worker = None
        self._live_preview_pending = None
        self._live_preview_request = 0
        self._live_detail_dialog = None
        # v11.18 PD-07: wall-clock run timer (includes pauses).
        self._run_clock_started = None
        self._run_clock_timer = QTimer(self)
        self._run_clock_timer.setInterval(1000)
        self._run_clock_timer.timeout.connect(self._tick_run_clock)
        # v11.18 PD-12: a stopped analysis may still be winding down; a click on
        # Phân tích is remembered and started once that worker has finished.
        self._analysis_stopping = False
        self._start_after_stop = None
        self._stop_requested_at = None
        self._history_active = False
        self._history_load_worker = None
        self._history_pending_entry = None
        self._history_generation = 0
        self._history_loading = False
        self._history_demand = ()
        self._history_terminal = set()
        self._history_ready_emitted = False
        self._history_first_thumbnail = False
        self._history_stale_ids = set()
        self._resume_available = False
        self._transfer_dialog = None
        from .desktop.background_tasks import TaskManager, Toast
        self.task_manager = TaskManager(self.session_catalog.connection, self)
        self.task_manager.taskFinished.connect(self._task_finished)
        self.task_manager.notificationWarning.connect(self._notification_warning)
        self._close_after_tasks = False

        from .desktop.otis_shell import build_shell
        from .desktop.otis_actions import install_actions
        from .desktop.general_settings import install_general_settings
        from .desktop.accessibility import configure_review_accessibility
        side, global_header_layout = build_shell(self)
        self.notification_toast = Toast(self)
        self.grid.thumbnailNeeded.connect(self._request_source_card)
        self.grid.historyViewportPainted.connect(self._history_viewport_painted, Qt.ConnectionType.QueuedConnection)
        install_actions(self, side)
        configure_review_accessibility(self)
        install_general_settings(self, global_header_layout)
        self._refresh_counters()

    def set_show_filter_results(self, shown: bool):
        shown = bool(shown)
        if self.show_results_toggle.isChecked() != shown:
            self.show_results_toggle.setChecked(shown)
        if self.grid.show_results != shown:
            self.grid.set_show_results(shown)
            self.large_review.refresh()
            if self._live_detail_dialog is not None:
                self._live_detail_dialog.set_show_results(shown)

    def _active_source_folder(self):
        if self.settings.source_mode == "RAW_ONLY":
            return self.raw_folder or self.source_folder
        return self.source_folder or self.raw_folder

    def _return_roots(self):
        primary = self._active_source_folder()
        partner = (self.raw_folder if self.settings.source_mode != "RAW_ONLY"
                   and self.raw_folder != primary else None)
        return primary, partner

    def _selected_source_roots(self):
        if self.launch_workflow_version >= 3:
            return self._selected_jpg, self._selected_raw
        return self.source_folder, self.raw_folder

    def _selected_source_folder(self):
        jpg, raw = self._selected_source_roots()
        return (raw or jpg) if self._picking_raw_only() else (jpg or raw)

    def _picking_raw_only(self):
        if self.launch_workflow_version >= 3:
            return self.mode.currentIndex() == 1
        return self.settings.source_mode == "RAW_ONLY"

    def _selected_source_matches_run(self):
        if self._picking_raw_only():
            return (self.settings.source_mode == "RAW_ONLY"
                    and self._selected_raw == self._active_source_folder())
        return (self.settings.source_mode != "RAW_ONLY"
                and self._selected_source_roots() == (self.source_folder, self.raw_folder)
                and self._has_selected_sources())

    def _show_raw_source_label(self, width):
        if self.launch_workflow_version >= 3:
            return self.mode.currentIndex() == 2 and width >= 1180
        return self.raw_folder is not None and width >= 1180

    def _has_selected_sources(self):
        jpg, raw = self._selected_source_roots()
        if self.mode.currentIndex() == 2:
            return jpg is not None and raw is not None
        return raw is not None if self._picking_raw_only() else jpg is not None

    def _select_active_source(self, path):
        note = self._match_mode_to_folder(path)
        if self._picking_raw_only():
            self.set_raw_folder(path)
        else:
            self.set_source_folder(path)
        if note and self._has_selected_sources():
            self.status_label.setText(note)

    def _match_mode_to_folder(self, path):
        """v11.18 PD-14: a RAW-only folder picks "Chỉ RAW", a folder with JPG picks "JPG + RAW".

        In "JPG + RAW" a RAW without its JPG is held back until the whole folder is
        scanned, so progress stayed at 0 for RAW-only shoots. "Hai thư mục" is left alone.
        """
        if self.launch_workflow_version < 3 or self.mode.currentIndex() not in (0, 1):
            return None
        from .desktop.source_kind import detect_source_kind
        kind = detect_source_kind(path, recursive=self.settings.recursive_scan)
        wanted = {"RAW_ONLY": 1, "JPG": 0}.get(kind)
        if wanted is None or wanted == self.mode.currentIndex():
            return None
        blocked = self.mode.blockSignals(True)
        try:
            self.mode.setCurrentIndex(wanted)
        finally:
            self.mode.blockSignals(blocked)
        return ("Thư mục chỉ có RAW: đã chuyển sang Chỉ RAW. Bấm Phân tích để bắt đầu." if wanted == 1
                else "Thư mục có JPG: đã chuyển sang JPG + RAW. Bấm Phân tích để bắt đầu.")

    def _tree_clicked(self, index):
        if index.model() is self.tree.model():
            index = self.tree.model().mapToSource(index)
        path = self.folder_model.filePath(index)
        if path and self.folder_model.isDir(index):
            self._select_active_source(Path(path))

    def _source_mode_changed(self, index: int):
        """Switch the source picker mode, preserving an active v3 run."""
        wanted = "RAW_ONLY" if index == 1 else "JPG_PLUS_RAW"
        if self.launch_workflow_version >= 3:
            self._selected_jpg = self._selected_raw = None
            self._selection_changed()
            return
        workers = (self._preview_worker, self._analysis_worker)
        if any(worker is not None and worker.isRunning() for worker in workers):
            self.mode.blockSignals(True)
            try:
                self.mode.setCurrentIndex(
                    1 if self.settings.source_mode == "RAW_ONLY" else 0
                )
            finally:
                self.mode.blockSignals(False)
            self.status_label.setText("Không thể đổi chế độ khi đang quét hoặc phân tích.")
            return
        if self.settings.source_mode == wanted:
            return
        self.settings.source_mode = wanted
        self._refresh_raw_source_label()
        if self.source_folder is not None or self.raw_folder is not None:
            self._refresh_source_preview()

    def _browse(self):
        title = "Chọn thư mục RAW" if self._picking_raw_only() else "Chọn thư mục ảnh"
        path = QFileDialog.getExistingDirectory(self, title, str(self._selected_source_folder() or Path.home()))
        if path:
            self._select_active_source(Path(path))

    def _browse_jpg(self):
        path = QFileDialog.getExistingDirectory(self, "Chọn thư mục JPG", str(self._selected_source_roots()[0] or Path.home()))
        if path:
            self.set_source_folder(Path(path))

    def _browse_raw(self):
        path = QFileDialog.getExistingDirectory(
            self, "Chọn thư mục RAW độc lập", str(self._selected_source_roots()[1] or Path.home())
        )
        if path:
            self.set_raw_folder(Path(path))

    def _path_entered(self):
        typed = self.path_entry.text().strip()
        path = Path(typed)
        if typed and (self.launch_workflow_version >= 3 or path.is_dir()):
            self._select_active_source(path)
        else:
            QMessageBox.warning(self, "Nguồn ảnh", "Thư mục không tồn tại.")

    @staticmethod
    def _validated_source(folder):
        candidate = Path(folder)
        if candidate.is_symlink() or getattr(candidate, "is_junction", lambda: False)():
            raise ValueError("Không thể chọn liên kết thư mục làm nguồn.")
        selected = candidate.resolve(strict=True)
        if not selected.is_dir():
            raise NotADirectoryError(selected)
        return selected

    def _confirm_source(self, folder, role):
        if self._close_pending:
            return
        try:
            selected = self._validated_source(folder)
        except ValueError as exc:
            self.status_label.setText(str(exc))
            self._refresh_raw_source_label()
            return
        except OSError:
            self.status_label.setText("Không truy cập được thư mục đã chọn.")
            self._refresh_raw_source_label()
            return
        if self._history_loading:
            self._cancel_history_loading()
        if role == "RAW":
            self._selected_raw = selected
            if self.mode.currentIndex() != 2:
                self._selected_jpg = None
        else:
            self._selected_jpg = selected
            if self.mode.currentIndex() != 2:
                self._selected_raw = None
        self._selection_changed()

    def _selection_changed(self):
        self._start_after_stop = None  # v11.18 PD-12: a new source cancels a queued start.
        self._refresh_raw_source_label()
        self._refresh_counters()
        if self._analysis_worker is not None and self._analysis_worker.isRunning():
            return
        if self._has_selected_sources():
            self.status_label.setText("Nguồn đã chọn. Bấm Phân tích để bắt đầu.")
        elif self.mode.currentIndex() == 2:
            self.status_label.setText("Chọn đủ thư mục JPG và RAW để phân tích.")
        else:
            self.status_label.setText("Chọn thư mục nguồn.")

    def set_source_folder(self, folder: Path):
        if self.launch_workflow_version >= 3:
            return self._confirm_source(folder, "JPG")
        if self._analysis_worker is not None and self._analysis_worker.isRunning():
            self.status_label.setText("Không thể thay nguồn khi đang phân tích ảnh.")
            return
        selected = Path(folder).resolve(strict=True)
        if not selected.is_dir():
            raise NotADirectoryError(selected)
        self.source_folder = selected
        self._refresh_raw_source_label()
        self._refresh_source_preview()

    def set_raw_folder(self, folder: Path):
        if self.launch_workflow_version >= 3:
            return self._confirm_source(folder, "RAW")
        if self._analysis_worker is not None and self._analysis_worker.isRunning():
            self.status_label.setText("Không thể thay RAW khi đang phân tích ảnh.")
            return
        selected = Path(folder).resolve(strict=True)
        if not selected.is_dir():
            raise NotADirectoryError(selected)
        self.raw_folder = selected
        self._refresh_raw_source_label()
        self._refresh_source_preview()

    def _refresh_raw_source_label(self):
        jpg, raw = self._selected_source_roots()
        raw_only = self._picking_raw_only()
        if self.launch_workflow_version >= 3:
            self.path_entry.setText(str((raw if raw_only else jpg) or ""))
            self.raw_folder_button.setVisible(self.mode.currentIndex() == 2)
        else:
            self.path_entry.setText(str(self._active_source_folder() or ""))
        raw_source = (raw or jpg) if raw_only else raw
        missing = "Chưa chọn thư mục ảnh RAW" if raw_only else "Chưa chọn thư mục RAW riêng"
        self.raw_folder_label.setText(f"RAW: {raw_source}" if raw_source else missing)
        self.raw_folder_button.setToolTip(str(raw) if raw else "")

    def _refresh_source_preview(self):
        self._scan_retry_worker = None
        if self._close_pending:
            return
        if self.launch_workflow_version >= 3:
            self._selection_changed()
            return
        self._history_active = False
        if self._history_preview_worker is not None and self._history_preview_worker.isRunning():
            self._history_preview_worker.requestInterruption()
        if self.source_folder is None and self.raw_folder is None:
            return
        if self._analysis_worker is not None and self._analysis_worker.isRunning():
            self.status_label.setText("Không thể đổi nguồn khi đang chạy.")
            return
        self._resume_available = False
        self._discard_analysis_events()
        self.live_lanes.setVisible(False)
        if self._preview_worker is not None and self._preview_worker.isRunning():
            # Don't block Qt while an old scan is cancelling; a new generation
            # will begin once the old cooperative worker exits.
            self._preview_worker.requestInterruption()
            self.preview_complete = False
            self.analyze_button.setEnabled(False)
            self._source_refresh_timer.start()
            return
        self._source_refresh_timer.stop()
        self._active_catalog_run_id = None
        self.transfer_button.setEnabled(False)
        self.model.replace([], reset_filters=True)
        self._preview_assets = []
        self._scan_diagnostics = []
        self.preview_complete = False
        self.analysis_finished = False
        self.live_analyzed_count = 0
        self.analyze_button.setEnabled(False)
        self.live_progress.phase(RunPhase.SCANNING)
        self._show_progress()
        self.status_label.setText("Đang quét ảnh nguồn (chưa chấm AI)…")
        self._preview_worker = PreviewWorker(
            self.source_folder, self.settings.source_mode, self.raw_folder, self,
            recursive=self.settings.recursive_scan,
        )
        self._preview_worker.generation = self._live_generation
        self._preview_worker.scanned.connect(self._source_scanned)
        self._preview_worker.failed.connect(self._worker_error)
        self._preview_worker.start()

    @Slot(int, object)
    def _source_scanned(self, generation, assets):
        if self._close_pending or generation != self._live_generation:
            return
        records = []
        overrides = self.review_history.current_overrides(asset.asset_id for asset in assets)
        for asset in assets:
            decision = PhotoDecision(asset.asset_id)
            saved = overrides.get(asset.asset_id)
            if saved is not None:
                decision.set_manual(saved, restored=True)
            records.append(PhotoAnalysis(asset=asset, decision=decision, status="PENDING"))
        self._card_generation = generation
        self.model.replace(records)
        self._preview_done(len(assets))

    @Slot(object)
    def _request_source_card(self, asset):
        # Paint supplies current viewport demand. Keep one decode in flight and
        # no backlog: the next repaint chooses from the then-visible cards.
        if (self._close_pending or self._history_loading or self._history_active
                or self._card_worker is not None or self._card_generation != self._live_generation):
            return
        worker = SourceCardWorker(asset, self._live_generation, self._preview_worker.thumbnails)
        self._card_worker = worker
        worker.finished.connect(self._source_card_finished, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(worker.deleteLater, Qt.ConnectionType.QueuedConnection)
        worker.start()

    @Slot()
    def _source_card_finished(self):
        worker = self._card_worker
        if worker is None or self.sender() is not worker:
            return
        self._card_worker = None
        if self._close_pending or self._history_loading or self._history_active:
            return
        if worker.generation == self._live_generation and worker.record is not None:
            current = self.model.find(worker.asset.asset_id)
            if current is not None and current.status == "PENDING":
                current.thumbnail_png = worker.record.thumbnail_png
                current.status = worker.record.status
                current.decision.issues.update(worker.record.decision.issues)
                current.decision.auto_keep = worker.record.decision.auto_keep
                current.diagnostics.extend(worker.record.diagnostics)
                self.model.upsert(current)
                if current.status != "PENDING":
                    self._schedule_live_update()
        self.grid.viewport().update()

    def _cancel_source_card(self):
        self._card_generation = None
        if self._card_worker is not None:
            self._card_worker.requestInterruption()

    @Slot(object)
    def _preview_photo(self, record: PhotoAnalysis):
        if self._close_pending:
            return
        sender = self.sender()
        if isinstance(sender, QThread) and sender is not self._preview_worker:
            return
        saved = self.session_store.load_override(record.asset.asset_id)
        if saved is not None:
            record.decision.set_manual(saved, restored=True)
        self.model.append(record)
        self._schedule_live_update()

    @Slot(int)
    def _preview_done(self, count: int):
        if self._close_pending:
            return
        sender = self.sender()
        if isinstance(sender, QThread) and sender is not self._preview_worker:
            return
        self._preview_assets = (
            list(self._preview_worker.scanned_assets)
            if self._preview_worker is not None else []
        )
        # Keep stable codes only: scan messages may contain relative filenames.
        self._scan_diagnostics = list(dict.fromkeys(
            value.partition(":")[0] for value in
            getattr(self._preview_worker, "scan_diagnostics", ())
        ))
        retry_scan = self._scan_retry_worker is self._preview_worker and self._preview_worker is not None
        self._scan_retry_worker = None
        self._live_render_timer.stop()
        self.preview_complete = True
        self.phase_label.setText("Quét thư mục xong · Chưa chấm ảnh")
        self.analyze_button.setEnabled(count > 0)
        self.status_label.setText(f"{count} Ảnh sẵn sàng — bấm Phân tích để chấm ảnh.")
        if self._scan_diagnostics:
            self.status_label.setText(
                self.status_label.text() + " Có lỗi quét thư mục; mở Kiểm tra lỗi để xem và thử lại."
            )
        self._refresh_counters()
        if retry_scan and count > 0:
            self.start_analysis(resume_cached=True, cpu_fallback=True)

    def _discard_analysis_events(self):
        # Native QThread interruption resets after finish; the token and
        # generation remain valid while its final Qt signals are queued.
        self._cancel_source_card()
        self._live_generation += 1
        self._reset_live_render()
        self._cancel_live_preview()
        worker = self._analysis_worker
        if worker is not None:
            token = getattr(worker, "cancel_token", None)
            if token is not None:
                token.cancel()
            worker.requestInterruption()

    def _accept_analysis_event(self):
        from .diagnostics import timing
        if self._close_pending:
            timing.mark("EVENT_REJECTED", reason="closing")
            return False
        worker, sender = self._analysis_worker, self.sender()
        if isinstance(sender, QThread) and sender is not worker:
            timing.mark("EVENT_REJECTED", reason="other_worker")
            return False
        if worker is not None:
            token = getattr(worker, "cancel_token", None)
            if token is not None and token.is_cancelled():
                timing.mark("EVENT_REJECTED", reason="cancelled")
                return False
            generation = getattr(worker, "run_generation", None)
            if generation is not None and generation != self._live_generation:
                timing.mark("EVENT_REJECTED", reason="generation")
                return False
            if worker.isInterruptionRequested():
                timing.mark("EVENT_REJECTED", reason="interrupted")
                return False
        return True

    def start_analysis(self, *, resume_cached=False, force_cold=False, cpu_fallback=False, retry_current=False, fresh=False):
        clicked_at = time.monotonic()
        streaming = self.launch_workflow_version >= 3
        if (streaming and self._analysis_stopping and self._analysis_worker is not None
                and self._analysis_worker.isRunning()):
            if not self._close_pending and not self._history_loading and self._has_selected_sources():
                self._start_after_stop = dict(resume_cached=resume_cached, force_cold=force_cold,
                                              cpu_fallback=cpu_fallback, retry_current=retry_current,
                                              fresh=fresh)
                self.status_label.setText("Đang dừng phiên trước. App sẽ tự phân tích khi dừng xong.")
            return
        fresh_token = None
        if fresh and streaming:
            from uuid import uuid4
            fresh_token = uuid4().hex
            force_cold = True
            resume_cached = False
        if self._close_pending or (self._analysis_worker is not None and self._analysis_worker.isRunning()):
            return
        if not streaming and (self._active_source_folder() is None
                              or not self.preview_complete or not self._preview_assets):
            return
        if streaming:
            if self._history_loading or self.cancel_button.isEnabled() or self._active_workers():
                return
            run_settings = self.settings
            if retry_current:
                roots = self.source_folder, self.raw_folder
                failed_worker = self._analysis_worker
                if (self._resume_available and failed_worker is not None
                        and failed_worker.source_roots == roots):
                    run_settings = failed_worker.settings
                    fresh_token = getattr(failed_worker,"fresh_cache_token",None)
            else:
                if not self._has_selected_sources():
                    return
                roots = self._selected_source_roots()
                source_mode = "RAW_ONLY" if self._picking_raw_only() else "JPG_PLUS_RAW"
                run_settings = replace(run_settings, source_mode=source_mode)
            if not any(roots):
                return
            if self.task_manager.conflicts_read(roots):
                self.status_label.setText("Nguồn đang có tác vụ ghi file. Hãy thử lại sau.")
                return
            try:
                self.source_folder, self.raw_folder = tuple(
                    self._validated_source(path) if path is not None else None for path in roots
                )
            except (OSError, ValueError):
                self.status_label.setText("Không truy cập được thư mục nguồn. Hãy kiểm tra đường dẫn và quyền đọc.")
                return
            run_settings = replace(run_settings, workflow_version=self.launch_workflow_version)
            if not retry_current:
                preferences = self.session_store.load_settings()
                run_settings = replace(run_settings, learn_preferences=preferences.learn_preferences,
                                       destination_root=preferences.destination_root)
                run_settings = self.profiles.configure_run(run_settings)
                if fresh_token:
                    run_settings = replace(run_settings,learn_preferences=False,studio_pitch_deg=None)
                run_settings = self.session_catalog.preferences.studio.for_new_analysis(run_settings)
                if not resume_cached:
                    from .otis_profiles import enable_raw_quality_revision

                    run_settings = enable_raw_quality_revision(run_settings)
            self.settings = run_settings
            self.profiles.set_running_policy(run_settings)
            self.model.replace([], reset_filters=True)
            self.preview_complete = False
            self._preview_assets = []
            self._found_count = 0
            self._scan_diagnostics = []
        if not resume_cached:
            self.set_show_filter_results(False)
        self.analysis_finished = False
        self.last_error = None
        self._resume_available = False
        self._active_catalog_run_id = None
        self._history_active = False
        self._cancel_history_loading()
        self.transfer_button.setEnabled(False)
        self.live_analyzed_count = 0
        self.analyze_button.setEnabled(False)
        self._cancel_live_preview()
        self._cancel_source_card()
        self._live_generation += 1
        self._reset_live_render()
        self._live_run_id = f"ui-run-{self._live_generation}"
        self.live_lanes.start(self._live_run_id, self._live_generation, keep_counts=resume_cached)
        self.live_lanes.set_source_line(self._run_source_line())
        self.live_lanes.setVisible(True)
        self._start_run_clock()
        self.live_progress.phase(RunPhase.INITIALIZING)
        self.live_progress.allow_eta_forecast = streaming and not (resume_cached or cpu_fallback or retry_current)
        self._render_live_updates(force=True)
        self._analysis_worker = AnalysisWorker(
            self.source_folder or self.raw_folder,
            self.settings, None if streaming else list(self._preview_assets), self
        )
        self._analysis_worker.model_health_provider = self._model_health_provider
        from .diagnostics.delivery_patch import fresh_cache_path
        self._analysis_worker.fresh_cache_token = fresh_token
        self._analysis_worker.checkpoint_path = fresh_cache_path(self.session_store.root,fresh_token)
        self._analysis_worker.resume_cached = resume_cached
        self._analysis_worker.force_cold = force_cold
        self._analysis_worker.cpu_fallback = cpu_fallback
        if (streaming and not (resume_cached or cpu_fallback or retry_current)
                and (self.settings.decision_policy or {}).get("delivery_selector_version") in (3,4)):
            from .workflows.adaptive_prefetch import RunStrategy
            self._analysis_worker.strategy=RunStrategy(self.general_settings_dialog.performance_auto(),(self.settings.decision_policy or {}).get("delivery_selector_version")==4,parallel_analysis=True)
        self._analysis_worker.source_roots = (self.source_folder, self.raw_folder)
        self._analysis_worker.run_generation = self._live_generation
        if streaming:
            self._analysis_worker.found.connect(self._stream_found)
            self._analysis_worker.manifest.connect(self._stream_manifest)
            self._analysis_worker.discovery_complete.connect(self._analysis_scan_total)
        self._analysis_worker.phase_changed.connect(self._analysis_phase)
        self._analysis_worker.remaining_origin.connect(self._analysis_origin)
        self._analysis_worker.sample.connect(self._analysis_sample)
        self._analysis_worker.progress.connect(self._analysis_progress)
        self._analysis_worker.grouping.connect(self._grouping_progress)
        self._analysis_worker.photo.connect(self._analysis_live_photo)
        self._analysis_worker.groups.connect(self._analysis_live_groups)
        self._analysis_worker.finished.connect(self._analysis_idle)
        self._analysis_worker.completed.connect(self._analysis_done)
        self._analysis_worker.failed.connect(self._worker_error)
        self._analysis_worker.clicked_at = clicked_at
        self._analysis_worker.start()
        if fresh_token:
            self.status_label.setText("Phân tích mới độc lập · Không dùng cache hoặc lựa chọn cũ.")
        self.pause_button.setEnabled(True)
        self.resume_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        if streaming:
            self._refresh_counters()

    @Slot(int)
    def _stream_found(self, count):
        if self._accept_analysis_event():
            self._found_count = count
            self._schedule_live_update()

    @Slot(object)
    def _analysis_scan_total(self, asset_ids):
        if self._accept_analysis_event():
            self.live_progress.confirm_manifest(asset_ids)
            self.live_analyzed_count = self.live_progress.analyzed
            self._render_live_updates(force=True)

    @Slot(object, object)
    def _stream_manifest(self, assets, diagnostics):
        if not self._accept_analysis_event():
            return
        self._preview_assets = list(assets)
        self.preview_complete = True
        self._scan_diagnostics = list(dict.fromkeys(d.partition(":")[0] for d in diagnostics))
        self.live_progress.reconcile_manifest(asset.asset_id for asset in assets)
        self.live_analyzed_count = self.live_progress.analyzed
        self._render_live_updates(force=True)

    @Slot(str)
    def _analysis_phase(self, phase):
        if not self._accept_analysis_event():
            return
        if self.live_progress.current_phase != phase:
            total = len(self._preview_assets) if self.launch_workflow_version < 3 else None
            self.live_progress.phase(RunPhase(phase), total=total)
            self._render_live_updates(force=True)

    @Slot(str)
    def _analysis_origin(self, origin):
        if self._accept_analysis_event():
            self.live_progress.set_remaining_origin(origin)

    @Slot(object)
    def _analysis_sample(self, sample):
        if not self._accept_analysis_event():
            return
        progress = self.live_progress
        first = progress.current_phase == RunPhase.SCANNING
        if first:
            progress.phase(RunPhase.ANALYZING)
        progress.record_sample(*sample)
        self.live_analyzed_count = progress.analyzed
        if first:
            self._render_live_updates(force=True)
        else:
            self._schedule_live_update()

    def _review_now(self):
        from .desktop.review_order import first_ready_review
        first = first_ready_review(self.model.analyses)
        if first is None:
            self.status_label.setText("Chưa có ảnh cần duyệt đã chốt.")
            return
        self.open_photo(first.asset.asset_id)

    @Slot(object)
    def _analysis_live_photo(self, record: PhotoAnalysis):
        """Update partial scores without waiting for final duplicate groups."""
        if not self._accept_analysis_event():
            return
        from .storage.review_locks import restore_scan_choice
        saved = restore_scan_choice(self, record)
        existing = self.model.find(record.asset.asset_id)
        if saved is not None:
            record.decision.set_manual(saved, restored=(
                existing is None or existing.decision.override is not saved or existing.decision.restored_override
            ))
        if existing is not None:
            if not record.thumbnail_png:
                record.thumbnail_png = existing.thumbnail_png
            if saved == existing.decision.override:
                record.decision.revision = max(record.decision.revision, existing.decision.revision)
        self.model.upsert(record)
        if self._live_run_id is not None:
            self.live_lanes.push(
                record,run_id=self._live_run_id,
                generation=self._live_generation
            )
        self._schedule_live_update()

    @Slot(object)
    def _analysis_live_groups(self, records):
        if not self._accept_analysis_event():
            return
        for record in records:
            current = self.model.find(record.asset.asset_id)
            if current is not None:
                record.decision.override = current.decision.override
                record.decision.restored_override = current.decision.restored_override
                record.decision.revision = current.decision.revision
                if not record.thumbnail_png:
                    record.thumbnail_png = current.thumbnail_png
            self.model.upsert(record)
        dialog = self._live_detail_dialog
        if self.settings.workflow_version >= 3 and dialog is not None:
            self._append_live_scene(dialog, records)
        self.live_lanes.setToolTip(
            "Nhóm tạm thời trong tối đa 128 ảnh vừa chấm; nhóm cuối dùng toàn bộ phiên.")
        self.live_lanes.load_results(
            records, run_id=self._live_run_id, generation=self._live_generation)
        self._schedule_live_update()

    def _append_live_scene(self, dialog, records):
        current = self.model.find(dialog.active_asset_id)
        group = current.decision.group_id if current else None
        if group:
            known = {r.asset.asset_id for r in dialog.records}
            additions = [r for r in records if r.decision.group_id == group
                         and r.asset.asset_id not in known]
            if additions:
                dialog.append_scene_records(additions)
                dialog.next_button.setEnabled(dialog.index + 1 < len(dialog.records))
                dialog.next_button.setText(f"Ảnh sau → · +{len(additions)} ảnh cùng cảnh")
                dialog.next_button.setAccessibleName(dialog.next_button.text())

    @Slot()
    def _analysis_idle(self):
        worker, sender = self._analysis_worker, self.sender()
        if self._close_pending or worker is None:
            return
        if isinstance(sender, QThread) and sender is not worker:
            return
        if (not worker.isRunning() and self._resume_available
                and (self.preview_complete or self.settings.workflow_version >= 3)
                and worker.source_roots == (self.source_folder, self.raw_folder)):
            self.resume_button.setEnabled(True)
            self.analyze_button.setEnabled(True)
        if self.launch_workflow_version >= 3:
            self._refresh_counters()
        if self._analysis_stopping and not worker.isRunning():
            self._stop_finished(worker)

    def _stop_finished(self, worker):
        """v11.18 PD-11/PD-12: log stop latency, then run a queued analysis once."""
        self._analysis_stopping = False
        requested, self._stop_requested_at = self._stop_requested_at, None
        path = getattr(worker, "trace_path", None)
        if path is not None and requested is not None:
            from .diagnostics import timing
            with timing.run_log(path):
                timing.mark("ANALYSIS_WORKER_FINISHED",
                            stop_ms=round((time.monotonic() - requested) * 1000))
        queued, self._start_after_stop = self._start_after_stop, None
        if queued is None:
            self.status_label.setText("Đã dừng. Kết quả tạm đã lưu; bấm Tiếp tục hoặc Phân tích.")
            return
        self._start_queued_analysis(queued, attempts=25)

    def _start_queued_analysis(self, queued, *, attempts):
        if self._close_pending or self._history_loading or not self._has_selected_sources():
            return
        if self._active_workers():
            # Other finish slots (thumbnails, detail prefetch) may still be draining.
            if attempts > 0:
                QTimer.singleShot(200, lambda: self._start_queued_analysis(queued, attempts=attempts - 1))
            else:
                self.status_label.setText("Đã dừng. Bấm Phân tích để chạy lại.")
            return
        self.start_analysis(**queued)

    def retry_analysis(self):
        if self._active_workers():
            self.status_label.setText("Đợi tác vụ đang chạy dừng trước khi thử lại.")
            return
        if self.launch_workflow_version >= 3:
            self.start_analysis(resume_cached=True, cpu_fallback=True, retry_current=True)
            return
        if {"SOURCE_SCAN_IO", "SOURCE_ENTRY_IO"}.intersection(self._scan_diagnostics):
            # Bind continuation to this exact worker. A source change or window
            # close invalidates it; old snapshots and manual review stay durable.
            self._refresh_source_preview()
            self._scan_retry_worker = self._preview_worker
            return
        self.start_analysis(resume_cached=True, cpu_fallback=True)

    def _reset_live_render(self):
        self._live_render_timer.stop()
        self._progress_cadence.reset()
        self._live_render_generation = self._live_generation
        self._live_measurement_label = ""

    def _arm_live_render(self):
        if self._live_render_generation != self._live_generation:
            return
        delay_ms = self._progress_cadence.delay_ms()
        if delay_ms is not None and (
                not self._live_render_timer.isActive() or self._live_render_timer.remainingTime() > delay_ms):
            self._live_render_timer.start(delay_ms)

    def _schedule_live_update(self):
        self._progress_cadence.mark_dirty()
        self._arm_live_render()

    def _show_progress(self):
        progress = self.live_progress
        worker = self._analysis_worker
        paused = worker is not None and worker.isRunning() and worker.is_paused
        label = progress.label
        if (self._live_run_id is not None and progress.total is None
                and progress.current_phase in (RunPhase.SCANNING, RunPhase.ANALYZING)):
            label = f"Đã tìm {self._found_count} · {label}"
        if paused:
            label = "Tạm dừng · " + label
        self.progress_bar.setValue(progress_value(progress.percent))
        self.phase_label.setText(f"{label} · {percent_text(progress.percent)}")
        self.live_lanes.update_progress(progress.analyzed, progress.total, found=self._found_count,
                                        phase=progress.current_phase, grouped=progress.grouped,
                                        group_total=progress.group_total, percent=progress.percent)
        summary = self.live_lanes.summary_only and not self.live_lanes.isHidden()
        if summary and progress.current_phase in (
                RunPhase.INITIALIZING, RunPhase.SCANNING, RunPhase.ANALYZING, RunPhase.GROUPING, RunPhase.SAVING):
            # v11.18: speed and remaining time live in the centre card, not the footer.
            self.status_label.setText("")
        elif self._live_run_id is not None and progress.current_phase in (
                RunPhase.INITIALIZING, RunPhase.SCANNING, RunPhase.ANALYZING, RunPhase.GROUPING, RunPhase.SAVING):
            self.status_label.setText(label + (" · " + self._live_measurement_label
                                              if self._live_measurement_label else ""))

    def _render_live_updates(self, *, force=False):
        self._live_render_timer.stop()
        if self._live_render_generation != self._live_generation:
            return
        show_progress, show_stats = self._progress_cadence.take(force=force)
        if show_stats:
            self._refresh_counters()
            self.live_lanes.flush()
            progress = self.live_progress
            rate, origin = progress.speed_per_second, progress.sample_origin
            eta, approximate_eta = progress.analysis_eta()
            self.live_lanes.set_speed(rate, eta, origin, approximate_eta=approximate_eta)
            self._live_measurement_label = measurement_text(rate, eta, origin, approximate_eta=approximate_eta)
        if show_progress:
            self._show_progress()
        self._arm_live_render()

    @Slot(int, int)
    def _grouping_progress(self, done: int, total: int):
        if self._accept_analysis_event():
            self.live_progress.group_advance(done, total)
            self._schedule_live_update()

    @Slot(int, int)
    def _analysis_progress(self, i: int, total: int):
        if not self._accept_analysis_event():
            return
        if self.sender() is self._analysis_worker and self._analysis_worker is not None:
            # The streaming counter here is final verification, not new photos.
            if self.live_progress.total is None:
                self.live_progress.set_total(total)
        else:
            self.live_progress.advance(i, total)
        self._schedule_live_update()

    @Slot(object)
    def _analysis_done(self, results: list[PhotoAnalysis]):
        if not self._accept_analysis_event():
            return
        from .diagnostics import timing
        timing.ui_checkpoint(self._analysis_worker, "DONE_START", photos=len(results))
        self.pause_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.live_progress.reconcile_manifest(item.asset.asset_id for item in results)
        self.live_progress.phase(RunPhase.SAVING)
        self._render_live_updates(force=True)
        self.phase_label.repaint()
        from .storage.review_locks import restore_scan_choice
        for item in results:
            existing = self.model.find(item.asset.asset_id)
            if not item.thumbnail_png and existing is not None:
                item.thumbnail_png = existing.thumbnail_png
            saved = restore_scan_choice(self, item, final=True)
            if saved is not None:
                item.decision.set_manual(saved, restored=(
                    existing is None or existing.decision.override is not saved or existing.decision.restored_override
                ))
            if existing is not None and saved == existing.decision.override:
                item.decision.revision = max(item.decision.revision, existing.decision.revision)
        if self.settings.workflow_version >= 3 and not results:
            self.live_progress.phase(RunPhase.FAILED)
            self._show_progress()
            self.analysis_finished = False
            self._resume_available = True
            self.resume_button.setEnabled(True)
            self.live_lanes.hide()
            if hasattr(self, "profiles"):
                self.profiles.finish_running_policy()
            scan_failed = {"SOURCE_SCAN_IO", "SOURCE_ENTRY_IO"}.intersection(self._scan_diagnostics)
            self.status_label.setText(
                "Không đọc được ảnh nguồn. Hãy kiểm tra quyền truy cập và thử lại."
                if scan_failed else "Không tìm thấy ảnh trong nguồn đã chọn. Có thể thử lại."
            )
            return
        from .culling.scenes import resolve_manual_choices
        roots = getattr(self._analysis_worker, "source_roots", None)
        source_root, raw_root = roots if roots is not None else (self.source_folder, self.raw_folder)
        run_settings = getattr(self._analysis_worker, "settings", self.settings)
        fresh_token = getattr(self._analysis_worker,"fresh_cache_token",None)
        if fresh_token:
            for item in results:
                item.quality_evidence["fresh_cache_token_v9"] = fresh_token
        try:
            from .culling.merge_review import stage_review_plans
            locked = {r.asset.asset_id for r in results if r.decision.override is not None}
            updated, _ = stage_review_plans(results, [], locked, run_settings)
            if updated:
                by_id = {r.asset.asset_id: r for r in updated}
                results = [by_id.get(r.asset.asset_id, r) for r in results]
            resolve_manual_choices(results)
            if any(r.quality_evidence.get("delivery_v9",{}).get("selector_version") in (2,3,4) for r in results):
                from .culling.delivery_context import reconcile_delivery
                reconcile_delivery(results)
            if source_root is None and raw_root is None:
                raise ValueError("MISSING_SOURCE_SCOPE")
            entry = self.session_catalog.record_run(
                source_root, raw_root,
                source_mode=run_settings.source_mode,
                records=results,
                settings=run_settings,
            )
            timing.mark_committed(getattr(self._analysis_worker, "trace_path", None),
                kind="analysis", run_id=entry.run_id, generation=self._live_generation,
                trace_id=getattr(self._analysis_worker, "trace_id", None),
                records=results, settings=run_settings)
            timing.ui_checkpoint(self._analysis_worker, "DONE_SAVED")
        except Exception as exc:
            # The visible completion/transfer gate follows durable persistence.
            self.analysis_finished = False
            self._active_catalog_run_id = None
            self.transfer_button.setEnabled(False)
            self.analyze_button.setEnabled(self.preview_complete)
            self.live_progress.phase(RunPhase.FAILED)
            self._show_progress()
            self.live_lanes.hide()
            self.last_error = f"SESSION_SAVE_FAILED:{type(exc).__name__}:{exc}"
            if hasattr(self, "profiles"):
                self.profiles.finish_running_policy()
            self.status_label.setText("Không lưu được phiên. Kiểm tra ổ đĩa rồi thử lại.")
            return
        self._active_catalog_run_id = entry.run_id
        current = self.model.get(self.grid.currentIndex())
        self.model.replace(results)
        if hasattr(self, "profiles"):
            self.profiles.set_active_policy(run_settings)
        if self.settings.workflow_version >= 3:
            if current is not None:
                anchored = self.model.visible_index(current.asset.asset_id)
                if anchored.isValid():
                    self.grid.setCurrentIndex(anchored)
            if self._live_detail_dialog is not None:
                self._append_live_scene(self._live_detail_dialog, results)
        if self._live_run_id is not None:
            self.live_lanes.load_results(
                results,run_id=self._live_run_id,
                generation=self._live_generation
            )
        self.live_lanes.flush()
        self.live_progress.complete()
        self._show_progress()
        self._resume_available = False
        self.analysis_finished = True
        self.live_lanes.setVisible(False)
        self.last_error = None
        self.transfer_button.setEnabled(self._active_catalog_run_id is not None)
        self.live_analyzed_count = len(results)
        self.analyze_button.setEnabled(True)
        self._refresh_counters(summary_note="")
        self.grid.viewport().update()
        timing.ui_checkpoint(self._analysis_worker, "DONE_SHOWN", photos=len(results),
                             successful=sum(r.status == "OK" for r in results))
        if self.launch_workflow_version >= 3 and self._active_catalog_run_id:
            self._notify_committed_result("analysis", self._active_catalog_run_id, run_settings, entry=entry,
                                          elapsed_s=self._run_clock_seconds(), folder=self._run_folder_name())

    def _make_error_dialog(self):
        from .desktop.errors_page import ErrorDialog
        from .storage.analysis_checkpoints import retryable_analysis
        items=[record for record in self.model.analyses if retryable_analysis(record)]
        details={
            "error":self.last_error or "Không có lỗi worker mới",
            "affected_assets":[record.asset.asset_id for record in items],
            "diagnostics":self._scan_diagnostics + [
                msg for record in items for msg in record.diagnostics
            ],
        }
        from .diagnostics.run_trace import collect_run_trace
        details["trace"] = collect_run_trace(
            self.session_catalog, self._active_catalog_run_id,
            self.session_store.root, self.model.analyses,
        )
        return ErrorDialog(
            code="WORKER_ERROR" if self.last_error else "SOURCE_DIAGNOSTICS",
            message=self.last_error or (
                "Thông tin xử lý ảnh và quét thư mục. Thử lại sẽ quét lại phần nguồn "
                "không truy cập được, rồi xử lý bằng mô hình CPU cục bộ đã xác minh."
            ),
            details=details,
            app_data_dir=self.session_store.root,
            on_retry=self.retry_analysis if self.preview_complete or self._resume_available else None,
            parent=self
        )


    def open_errors(self):
        dialog = self._make_error_dialog()
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def export_error_report(self):
        dialog = self._make_error_dialog()
        try:
            dialog.export_report()
            if not dialog.export_error.isHidden():
                dialog.exec()
        finally:
            dialog.deleteLater()

    def _worker_error(self, message: str):
        if self._close_pending:
            return
        sender = self.sender()
        if isinstance(sender, PreviewWorker) and sender.generation not in (None, self._live_generation):
            return
        if isinstance(sender, AnalysisWorker) and not self._accept_analysis_event():
            return
        if isinstance(sender, QThread) and sender not in (self._preview_worker, self._analysis_worker):
            return
        self.pause_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.live_progress.phase(RunPhase.FAILED)
        self._render_live_updates(force=True)
        self.live_lanes.hide()
        self.last_error = message
        self._resume_available = True
        self.resume_button.setEnabled(self.preview_complete or self.settings.workflow_version >= 3)
        self.analyze_button.setEnabled(self.preview_complete)
        if hasattr(self, "profiles"):
            self.profiles.finish_running_policy()
        self.status_label.setText("Có lỗi khi xử lý ảnh.")
        self._error_box = QMessageBox(
            QMessageBox.Icon.Warning, "Lọc ảnh", message,
            QMessageBox.StandardButton.Ok, self
        )
        self._error_box.open()  # non-modal, never blocks test or live worker signals

    def set_filter(self, value: str):
        self.live_progress.select_lane("ANY")
        self.model.set_filter(value)
        self._refresh_issue_counts()

    def set_issue_filter(self, issue: str):
        self.live_progress.select_lane("ANY" if "/" in issue else issue)
        self.model.set_issue(issue)
        self._sync_detail_filter()

    def _sync_detail_filter(self):
        if self.model.filter_index is not None:
            self.filter_controls.select_key(self.model.issue_filter)
        else:
            self.detail_filter.setCurrentIndex(max(0, self.detail_filter.findData(self.model.issue_filter)))
        n = len(self.model.context_ids)
        self.context_count.setText(f"+ {n} ảnh đối chiếu" if n else "")

    def _refresh_issue_counts(self):
        if self.model.filter_index is not None:
            self.filter_controls.refresh(self.model.active_filter, self.model.filter_index)
            self._sync_detail_filter()
            return
        counts = dict.fromkeys(self.issue_buttons, 0)
        from .desktop.review_filters import LABELS, breakdown, matches
        records = [r for r in self.model.analyses if self.model.matches_outcome(r)]
        for record in records:
            for issue in counts:
                counts[issue] += matches(record, issue)
        reasons, signs = breakdown(records)
        picker = self.detail_filter
        # PySide 6.9 retains item() wrappers. Clear through the model binding so
        # it releases them before Qt can reuse the deleted C++ item addresses.
        picker.model().clear()
        picker.addItem("Lọc chi tiết…", "ANY")
        for heading, kind, values in (("Lý do chính · mỗi ảnh một lý do", "why", reasons),
                                      ("Dấu hiệu · một ảnh có thể có nhiều", "tag", signs)):
            picker.addItem(heading)
            picker.model().item(picker.count()-1).setEnabled(False)
            for key in sorted(values, key=lambda k: LABELS.get(k, k)):
                label = LABELS.get(key, key)
                picker.addItem(f"{label} · {values[key]}", f"{kind}/{key}")
        if "/" in self.model.issue_filter and picker.findData(self.model.issue_filter) < 0:
            key = self.model.issue_filter.split("/", 1)[1]
            picker.addItem(f"{LABELS.get(key, key)} · 0", self.model.issue_filter)
        self._sync_detail_filter()
        for issue, count in counts.items():
            button = self.issue_buttons[issue]
            button.setText(f"{self._issue_button_labels[issue]} {count}")
            button.setAccessibleName(button.text())
            button.setToolTip("Số ảnh riêng biệt trong mục này. Một ảnh có thể mang nhiều dấu hiệu.")

    def _refresh_counters(self, *, summary_note: str | None = None):
        total = len(self.model.analyses)
        if self.model.filter_index is not None:
            counts = self.model.filter_index.counts
            kept, review, rejected, reserve = (counts[key]["ANY"] for key in ("KEEP", "REVIEW", "REJECT", "RESERVE"))
            has_moments = bool(counts["ALL"]["SAME_MOMENT"])
        else:
            from .culling.keep_budget import REASON as _reserve_reason
            from .core import policy_disposition as _disposition
            outcomes = [record_outcome(record) for record in self.model.analyses]
            review = sum(needs_review(record) for record in self.model.analyses)
            reserve = sum(bool(r.quality_evidence.get("policy_result")) and _disposition(
                r.status, r.decision, r.quality_evidence) == ("reject", _reserve_reason) for r in self.model.analyses)
            rejected, kept = outcomes.count(False) - reserve, outcomes.count(True)
            has_moments = any("SAME_MOMENT" in r.decision.issues for r in self.model.analyses)
        self.all_btn.setText(f"Tất cả {total}")
        compact = self.launch_workflow_version >= 3
        if compact and self.analysis_finished and self.model.active_filter == "ALL" and (kept or review or rejected):
            self.model.set_filter("KEEP" if kept else "REVIEW" if review else "REJECT")
        # v11.18: the rejected bucket is "Bỏ" (mostly duplicates), not "Lỗi".
        self.rej_btn.setText(f"Bỏ {rejected}")
        self.keep_btn.setText(f"Đạt {kept}")
        self.review_btn.setText(f"Duyệt {review}" if compact else f"Cần duyệt {review}")
        self.reserve_btn.setText(f"Dự phòng {reserve}")
        self.reserve_btn.setVisible(compact and bool(reserve or self.model.active_filter == "RESERVE"))
        # QAccessible reads explicit accessibleName, not updated QPushButton.text
        # when _button() assigned an initial static name at construction.
        for control in (self.all_btn, self.rej_btn, self.keep_btn, self.review_btn, self.reserve_btn):
            control.setAccessibleName(control.text())
        self._refresh_issue_counts()
        # Only a completed review summary follows decision changes. Keep
        # separate worker progress, cancellation and diagnostic notices.
        if self.analysis_finished and (
            summary_note is not None or self.status_label.text().startswith(("Đã lọc ", "Đã mở lại "))
        ):
            title = "Đã mở lại" if self._history_active else "Đã lọc"
            summary = f"{title} {total} ảnh · Bỏ {rejected} · Đạt {kept} · Cần duyệt {review}"
            if reserve:
                summary += f" · Dự phòng {reserve}"
            unclassified = total - rejected - kept - review - reserve
            if unclassified:
                summary += f" · Chưa phân loại {unclassified}"
            if self._scan_diagnostics:
                summary += " · Có lỗi quét thư mục; mở Kiểm tra lỗi"
            if summary_note:
                summary += f" · {summary_note}"
            from .diagnostics.delivery_patch import delivery_status
            delivery_note = delivery_status(self.model.analyses)
            if delivery_note:
                summary += " · " + delivery_note
            from .culling.keep_budget import budget_status
            budget_note = budget_status(self.model.analyses)
            if budget_note:
                summary += " · " + budget_note
            self.status_label.setText(summary)
        run_id = self._active_catalog_run_id or ""
        asset_ids = self._legacy_review_asset_ids()
        from .diagnostics.delivery_patch import fresh_run_active
        review_allowed=not fresh_run_active(self)
        self.undo_button.setEnabled(review_allowed and self.review_history.can_undo(run_id=run_id, legacy_asset_ids=asset_ids))
        self.redo_button.setEnabled(review_allowed and self.review_history.can_redo(run_id=run_id, legacy_asset_ids=asset_ids))
        self._shell_state.counts(total, kept, rejected, review)
        self.otis_actions.refresh(kept=kept, rejected=rejected, review=review)

    def set_manual_choice(self, asset_id: str, keep: bool, *, single=False):
        if self._history_loading:
            return 0
        record = self.model.find(asset_id)
        if record is None:
            return
        if record.status not in ("OK", "PENDING"):
            self.status_label.setText(
                "Ảnh không đọc được hoặc RAW chưa hỗ trợ; không thể quyết định."
            )
            return
        if single:
            if record.decision.override is keep:
                return 0
            if keep and record.quality_evidence.get("burst_v3", {}).get("single_clean_pick"):
                from .culling.scenes import has_deliverable_source
                if not has_deliverable_source(record):
                    self.status_label.setText("Kiểm tra lại tệp nguồn trước khi giữ ảnh.")
                    return 0
            return self._record_changes([(asset_id, record.decision.override, keep)])
        from .culling.merge_review import merge_partners
        partners = [r for r in merge_partners(self.model.analyses, record) if r.status == "OK"]
        return self._record_review([record, *partners], keep)

    @Slot(str)
    def keep_photo(self, asset_id: str) -> int:
        if self._history_loading or self._close_pending:
            return 0
        record = self.model.find(asset_id)
        if record is None:
            return 0
        from .desktop.issue_presentation import displayed_outcome
        if displayed_outcome(record) is True:
            return 0
        return self.set_manual_choice(asset_id, True) or 0

    def _source_family_scope(self):
        from .workflows.reclassification_evidence import SourceFamilyScope

        return SourceFamilyScope(self.source_folder, self.raw_folder, self.settings.source_mode,
                                 self.settings.recursive_scan)

    def _merge_pair_identity(self, rows):
        return (self._active_catalog_run_id, self._live_generation, self.source_folder,
                self.raw_folder, self.settings.source_mode, self.settings.recursive_scan,
                tuple((row.decision.revision, row.asset.path, row.asset.companions,
                       {path: dict(values) for path, values in row.source_fingerprints.items()})
                      for row in rows))

    def _verify_merge_pair(self, rows):
        from .culling.scenes import has_deliverable_source
        from .desktop.reclassification_worker import ReclassificationWorker

        if (self._active_catalog_run_id is None or self._history_loading or self._close_pending
                or self._settings_worker is not None
                or any(row is None or not has_deliverable_source(row) for row in rows)):
            raise ValueError("Chỉ ghim được hai ảnh nguồn hợp lệ của phiên đã lưu.")
        expected = self._merge_pair_identity(rows)
        if self.task_manager.conflicts_read(expected[2:4]):
            raise ValueError("Nguồn đang có tác vụ ghi file.")
        worker = ReclassificationWorker(rows, source_scope=self._source_family_scope(), parent=self)
        contexts, _ = self._run_evidence_validation(worker)
        if contexts is None or not all(contexts[row.asset.asset_id].source_matches(row) for row in rows):
            raise ValueError("Ảnh nguồn hoặc tệp đi kèm đã thay đổi.")
        return expected

    def _check_merge_pair_scope(self, rows, expected):
        if (any(row is None for row in rows) or self._merge_pair_identity(rows) != expected):
            raise ValueError("Phiên ảnh hoặc quyết định đã thay đổi. Hãy thử lại.")
        entry = self.session_catalog._entry(expected[0])
        if ((entry.source_root, entry.raw_root, entry.source_mode) != expected[2:5]
                or self.task_manager.conflicts_read(expected[2:4])):
            raise ValueError("Nguồn phiên ảnh đã thay đổi.")

    def keep_pair_as_merge_sources(self, left_id: str, right_id: str) -> int:
        """Pin two verified source families in one durable review batch."""
        from .culling.merge_review import EXTERNAL, PAIR, PROTECT, pending_pair, plan_overlaps
        from .culling.scenes import has_deliverable_source

        if (left_id == right_id or self._active_catalog_run_id is None or not self.analysis_finished
                or self._history_loading or self._close_pending or self._settings_worker is not None):
            return 0
        pair = sorted((left_id, right_id))

        def current_pair():
            rows = [self.model.find(key) for key in pair]
            if any(row is None or not has_deliverable_source(row) for row in rows):
                raise ValueError("Chỉ ghim được hai ảnh nguồn hợp lệ của phiên đã lưu.")
            if all(pending_pair(row) == tuple(pair) and row.decision.override is True
                   and row.quality_evidence.get(PROTECT) for row in rows):
                return None
            if (any(row.decision.override is False or any(row.quality_evidence.get(key)
                    for key in (PAIR, PROTECT, EXTERNAL)) for row in rows)
                    or plan_overlaps(self.model.analyses, set(pair))):
                raise ValueError("Ảnh đã thuộc nguồn ghép hoặc đã khóa Bỏ.")
            return rows

        try:
            rows = current_pair()
            if rows is None:
                return 0
            expected = self._verify_merge_pair(rows)
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.status_label.setText(f"Không thể ghim nguồn ghép. {exc}")
            return 0

        def operation():
            current = current_pair()
            if current is None:
                return []
            self._check_merge_pair_scope(current, expected)
            run_id = expected[0]
            self.review_history.record_many(
                [(row.asset.asset_id, row.decision.override, True) for row in current],
                run_id=run_id, legacy_asset_ids=self._legacy_review_asset_ids(),
                merge={"before": dict.fromkeys(pair), "after": dict.fromkeys(pair, pair)},
            )
            return [(key, True) for key in pair]

        return self._commit_review(operation)

    @Slot(str)
    def toggle_keep(self, asset_id: str):
        record = self.model.find(asset_id)
        if record is None:
            return
        from .desktop.issue_presentation import displayed_outcome
        self.set_manual_choice(asset_id, displayed_outcome(record) is not True)

    def apply_group_quota(self, policy: str, count: int, percent: int):
        """Rerank from cached observations, preserve manual overrides."""
        if policy not in ("COUNT", "PERCENT"):
            raise ValueError("INVALID_GROUP_POLICY")
        from .domain.settings import validate_settings
        validate_settings({
            "keep_policy": policy,
            "keep_count": count,
            "keep_percent": percent,
        })
        draft = replace(self.settings, keep_policy=policy, keep_count=count, keep_percent=percent)
        try:
            self._commit_settings(draft, reclassify=True)
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.status_label.setText(f"Không thể lưu hạn mức nhóm. {exc}")
            return
        quota = str(count) if policy == "COUNT" else f"{percent}%"
        note = f"Đã áp dụng hạn mức nhóm: {policy} {quota}"
        if self.analysis_finished:
            self._refresh_counters(summary_note=note)
        else:
            self.status_label.setText(note)

    def open_group_review(self, group_id: str | None = None):
        if self._history_loading:
            return
        from .desktop.group_review import GroupReviewDialog
        if not isinstance(group_id, str):
            group_id = None
        selected_asset = self.model.find(group_id) if group_id else None
        if selected_asset is not None and selected_asset.decision.group_id:
            item = selected_asset
        elif group_id:
            item = next(
                (record for record in self.model.analyses
                 if record.decision.group_id == group_id), None
            )
        else:
            selected = [
                self.model.get(index) for index in self.grid.selectedIndexes()
            ]
            item = next(
                (record for record in selected
                 if record is not None and record.decision.group_id), None
            )
        if item is None:
            item = next(
                (record for record in self.model.analyses
                 if record.decision.group_id), None
            )
        if item is None:
            self.status_label.setText("Chưa có nhóm ảnh trùng để đánh giá.")
            return
        if item.quality_evidence.get('burst_v3'):
            from .desktop.scene_review import SceneReviewDialog
            dialog = SceneReviewDialog(
                self.model.analyses, group_id=item.decision.group_id, initial_asset_id=item.asset.asset_id,
                current_records=lambda: self.model.analyses, on_representative=lambda key: self.choose_representative(key, exclusive=True),
                on_set_decision=self.set_manual_choice, on_undo=self.undo_review, on_redo=self.redo_review,
                parent=self,
            )
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()
            return
        dialog = GroupReviewDialog(
            self.model.analyses, group_id=item.decision.group_id,
            keep_percent=self.settings.keep_percent,
            keep_count=self.settings.keep_count,
            keep_policy=self.settings.keep_policy,
            current_records=lambda: self.model.analyses,
            on_set_decision=self.set_manual_choice,
            on_undo=self.undo_review,
            on_redo=self.redo_review,
            on_quota=self.apply_group_quota,
            parent=self,
        )
        dialog.exec()

    def _refilter_preserving_selection(self, selected_asset_ids: set[str] | None = None, *, changed=()):
        if selected_asset_ids is None:
            selected_asset_ids = {
                record.asset.asset_id
                for index in self.grid.selectedIndexes()
                if (record := self.model.get(index)) is not None
            }
        self.model.refilter(changed=changed)
        selection = self.grid.selectionModel()
        for row in range(self.model.rowCount()):
            index = self.model.index(row, 0)
            record = self.model.get(index)
            if record is not None and record.asset.asset_id in selected_asset_ids:
                selection.select(index, QItemSelectionModel.SelectionFlag.Select)

    def bulk_set_selected(self, keep: bool) -> int:
        """One user action and one undo operation for all selected photos."""
        records = [self.model.get(index) for index in self.grid.selectedIndexes()]
        records = [record for record in records if record is not None]
        if not records:
            return 0
        if any(rec.status != "OK" for rec in records):
            self.status_label.setText(
                "Vùng chọn có ảnh chưa phân tích hoặc không đọc được; không thay đổi ảnh nào."
            )
            return 0
        return self._record_review(records, keep)

    def choose_representative(self, asset_id: str, *, exclusive=False) -> int:
        record = self.model.find(asset_id)
        if record is None:
            return 0
        set_id = record.quality_evidence.get('burst_v3', {}).get('set_id')
        if not set_id:
            return 0
        from .culling.scenes import has_deliverable_source
        if not has_deliverable_source(record):
            self.status_label.setText("Kiểm tra lại tệp nguồn trước khi chọn ảnh này làm đại diện.")
            return 0
        if record.quality_evidence["burst_v3"].get("single_clean_pick"):
            return self._record_review([record], True)
        members = [r for r in self.model.analyses if r.quality_evidence.get('burst_v3', {}).get('set_id') == set_id]
        # Only the explicitly selected/replaced representatives become manual observations.
        locks = [r for r in members if r.decision.override is True]
        if exclusive:
            others = [r for r in members if r is not record and record_outcome(r) is True]
            if any(r.quality_evidence.get("merge_protected") for r in others):
                self.status_label.setText("Bộ có ảnh đang dùng để ghép. Hãy kiểm tra kế hoạch ghép trước.")
                return 0
            locks = [r for r in others if r.decision.override is True or
                     r.quality_evidence.get("policy_result", {}).get(
                         "moment_action" if r.quality_evidence["burst_v3"].get("state") == "MOMENT" else "duplicate_action"
                     ) in {"keep", "review"}]
        elif len(locks) > 1:
            self.status_label.setText('Nhiều ảnh đang khóa Giữ. Đổi lựa chọn tay trước khi chọn một đại diện.')
            return 0
        changes = [(r.asset.asset_id, r.decision.override, False) for r in locks if r is not record]
        changes.append((asset_id, record.decision.override, True))
        return self._record_changes(changes)

    def _record_review(self, records, keep: bool) -> int:
        from .culling.merge_review import merge_partners, pending_pair

        selected_rows = {row.asset.asset_id: row for row in records}
        for row in records:
            if pending_pair(row):
                for other in merge_partners(self.model.analyses, row):
                    selected_rows[other.asset.asset_id] = other
        records = selected_rows.values()
        if not keep:
            return self._record_changes([(r.asset.asset_id, r.decision.override, False) for r in records])
        selected = {}
        grouped = {}
        for row in sorted(records, key=lambda r: (r.decision.machine_rank or 10**9, r.asset.asset_id)):
            rel = row.quality_evidence.get("burst_v3", {})
            if rel.get("single_clean_pick") and not pending_pair(row):
                from .culling.scenes import has_deliverable_source
                if not has_deliverable_source(row):
                    self.status_label.setText("Kiểm tra lại tệp nguồn trước khi đổi ảnh được giữ trong nhóm trùng.")
                    return 0
                grouped.setdefault(rel["set_id"], row.asset.asset_id)
            else:
                selected[row.asset.asset_id] = True
        for row in self.model.analyses if grouped else ():
            set_id = row.quality_evidence.get("burst_v3", {}).get("set_id")
            if set_id in grouped:
                if grouped[set_id] == row.asset.asset_id:
                    selected[row.asset.asset_id] = True
                elif row.decision.override is True:
                    selected[row.asset.asset_id] = False
        return self._record_changes([(key, self.model.find(key).decision.override, value)
                                     for key, value in selected.items()])


    def _legacy_review_asset_ids(self):
        from .diagnostics.delivery_patch import saved_fresh_token
        # A saved isolated run may only undo/redo events from its own run ID.
        return set() if saved_fresh_token(self.model.analyses) else self.model.asset_ids()

    def _record_changes(self, changes) -> int:
        def record_changes():
            self.review_history.record_many(
                changes, run_id=self._active_catalog_run_id,
                legacy_asset_ids=self._legacy_review_asset_ids(),
            )
            return [(asset_id, after) for asset_id, before, after in changes]
        return self._commit_review(record_changes)

    def _commit_review(self, operation, *, undo=False) -> int:
        if self._history_loading or self._close_pending:
            return 0
        from .diagnostics.delivery_patch import fresh_run_active
        if fresh_run_active(self):
            self.status_label.setText("Chờ phân tích mới hoàn tất trước khi duyệt thủ công.")
            return 0
        staged = []
        revisions = {}
        try:
            with atomic_write(self.session_catalog.connection):
                changes = operation()
                merge = self.review_history.take_merge()
                if not changes:
                    return 0
                if isinstance(changes, tuple):
                    changes = [changes]
                choices = {}
                if undo and self._active_catalog_run_id is not None:
                    from .storage.review_locks import applied_run_choices
                    choices = applied_run_choices(self.session_catalog.connection, self._active_catalog_run_id)
                for asset_id, value in changes:
                    current = self.model.find(asset_id)
                    if current is None:
                        raise ValueError("Ảnh của lần chỉnh sửa này không có trong phiên đang mở.")
                    revisions[asset_id] = current.decision.revision
                    decision = replace(current.decision, override=value,
                                       revision=current.decision.revision + 1,
                                       restored_override=value is not None and undo and choices.get(asset_id) is not value)
                    staged.append(replace(current, decision=decision))
                manual_ids = set(revisions)
                if merge is None:
                    from .culling.scenes import stage_related_choices
                    staged = stage_related_choices(self.model.analyses, staged)
                else:
                    from .culling.merge_review import apply_merge_state
                    staged = apply_merge_state(self.model.analyses, staged, merge, self.settings)
                if self.settings.workflow_version >= 3:
                    from .storage.review_locks import remember_review_lock
                    for rec in staged:
                        if rec.asset.asset_id in manual_ids:
                            remember_review_lock(self.session_catalog.connection, rec,
                                                 (self.source_folder, self.raw_folder))
                plans_changed = merge is not None
                if merge is None:
                    from .culling.merge_review import stage_review_plans
                    staged, plans_changed = stage_review_plans(self.model.analyses, staged, manual_ids, self.settings)
                for rec in staged:
                    if rec.asset.asset_id not in revisions:
                        revisions[rec.asset.asset_id] = rec.decision.revision
                        rec.decision.revision += 1
                if self._active_catalog_run_id is not None:
                    self.session_catalog.update_decisions(self._active_catalog_run_id, staged,
                                                          expected_revisions=revisions, manual_review=True,
                                                          manual_asset_ids=manual_ids,
                                                          persist_retouch=plans_changed)
        except (sqlite3.Error, OSError, ValueError) as exc:
            self.review_history.take_merge()
            self.status_label.setText(f"Không thể lưu quyết định. {exc}")
            return 0

        self.session_store.save_overrides(dict(changes))
        selected = {r.asset.asset_id for index in self.grid.selectedIndexes()
                    if (r := self.model.get(index)) is not None}
        for snapshot in staged:
            asset_id = snapshot.asset.asset_id
            current = self.model.find(asset_id)
            current.decision = snapshot.decision
            current.quality_evidence = snapshot.quality_evidence
            if plans_changed:
                current.face_evidence = snapshot.face_evidence
            self.grid.card_delegate.invalidate(asset_id)
        self._refilter_preserving_selection(selected, changed=staged)
        self._refresh_counters()
        self.grid.viewport().update()
        return len(changes)

    def undo_review(self):
        return self._commit_review(lambda: self.review_history.undo(
            run_id=self._active_catalog_run_id or "", legacy_asset_ids=self._legacy_review_asset_ids(),
        ), undo=True)

    def redo_review(self):
        if self._history_loading or self._close_pending:
            return 0
        scope = dict(run_id=self._active_catalog_run_id or "", legacy_asset_ids=self._legacy_review_asset_ids())
        try:
            pending = self.review_history.pending_merge_redo(**scope)
            if pending is not None:
                _, ids = pending
                expected = self._verify_merge_pair([self.model.find(key) for key in ids])
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.status_label.setText(f"Không thể làm lại quyết định. {exc}")
            return 0

        def operation():
            if self.review_history.pending_merge_redo(**scope) != pending:
                raise ValueError("Lịch sử đã thay đổi. Hãy thử lại.")
            if pending is not None:
                self._check_merge_pair_scope([self.model.find(key) for key in ids], expected)
            return self.review_history.redo(**scope)

        return self._commit_review(operation)

    def open_issue_evidence(self, asset_id: str, issue: str):
        record = self.model.find(asset_id)
        if record is None or issue not in record.decision.issues:
            return
        self.open_photo(asset_id, focus_issue=issue)

    def _live_preview_scope(self):
        return (self._live_generation, self._live_run_id, self.source_folder,
                self.raw_folder, self.settings.source_mode)

    def _cancel_live_preview(self):
        self._live_preview_request += 1
        self._live_preview_pending = None
        if self._live_preview_worker is not None:
            self._live_preview_worker.cancel()

    @Slot(str, int)
    def _request_live_thumbnail(self, asset_id: str, size: int):
        if (self._close_pending or size != 512 or self._live_run_id is None
                or self.live_lanes.run_id != self._live_run_id
                or self.live_lanes.generation != self._live_generation):
            return
        record = self.model.find(asset_id)
        if record is None or asset_id not in self.live_lanes.visible_asset_ids():
            return
        scope = self._live_preview_scope()
        worker = self._live_preview_worker
        if (worker is not None and not worker.is_cancelled()
                and worker.record.asset.asset_id == asset_id and worker.scope == scope
                and not self.live_lanes.has_preview_for(asset_id)):
            return
        self._cancel_live_preview()
        if self.live_lanes.has_preview_for(asset_id):
            return
        self._live_preview_pending = (self._live_preview_request, scope, record)
        self._start_live_preview()

    def _start_live_preview(self):
        if (self._close_pending or self._live_preview_worker is not None
                or self._live_preview_pending is None):
            return
        request_id, scope, record = self._live_preview_pending
        self._live_preview_pending = None
        if request_id != self._live_preview_request or scope != self._live_preview_scope():
            return
        from .desktop.live_photo_preview import LivePhotoPreviewWorker
        worker = LivePhotoPreviewWorker(record, request_id, scope, self)
        self._live_preview_worker = worker
        worker.finished.connect(self._live_preview_ready, Qt.ConnectionType.QueuedConnection)
        worker.start()

    @Slot()
    def _live_preview_ready(self):
        worker = self._live_preview_worker
        if worker is None or self.sender() is not worker:
            return
        self._live_preview_worker = None
        try:
            asset_id = worker.record.asset.asset_id
            current = self.model.find(asset_id)
            if (self._close_pending or worker.is_cancelled()
                    or worker.request_id != self._live_preview_request
                    or worker.scope != self._live_preview_scope() or current is None
                    or current.asset.path != worker.record.asset.path
                    or current.asset.companions != worker.record.asset.companions
                    or current.source_fingerprints != worker.record.source_fingerprints):
                return
            message = ("Tệp nguồn đã thay đổi; phân tích lại để xem trước."
                       if worker.fresh is False else "Không có ảnh xem trước; di chuột lại để thử lại.")
            accepted = self.live_lanes.accept_thumbnail(
                asset_id, worker.png, run_id=self._live_run_id,
                generation=self._live_generation, message=message,
            )
            if accepted and worker.png:
                current.thumbnail_png = worker.png
                self.model.upsert(current, thumbnail_only=True)
        finally:
            worker.deleteLater()
            self._start_live_preview()

    @Slot(str)
    def _open_live_photo(self, asset_id: str):
        # v11.18 PD-05: no photo detail while a v3 run is in progress (v2 unchanged).
        if self.launch_workflow_version >= 3 and (self.cancel_button.isEnabled()
                                                  or not self.live_lanes.isHidden()):
            return
        self.live_lanes.hover_photo(asset_id)
        self.open_photo(asset_id)

    def _run_source_line(self):
        from .otis_profiles import MODE_LABELS, mode_key
        folder = self.source_folder or self.raw_folder
        policy = self.settings.decision_policy or {}
        parts = [folder.name if folder is not None else "",
                 policy.get("name") or "", MODE_LABELS.get(mode_key(policy), ""),
                 self.mode.currentText()]
        return " · ".join(part for part in parts if part)

    def _start_run_clock(self):
        self._run_clock_started = time.monotonic()
        self.live_lanes.set_elapsed(0)
        self._run_clock_timer.start()

    def _run_clock_seconds(self):
        if self._run_clock_started is None:
            return None
        return max(0, int(time.monotonic() - self._run_clock_started))

    def _tick_run_clock(self):
        if self._close_pending or self._run_clock_started is None or self.live_lanes.isHidden():
            self._run_clock_timer.stop()
            return
        self.live_lanes.set_elapsed(self._run_clock_seconds())

    @Slot(str)
    def open_photo(self, asset_id: str, *, focus_issue: str | None = None, show_details=False):
        if self._history_loading:
            return
        record = self.model.find(asset_id)
        if record is None:
            return
        from .desktop.detail_dialog import PhotoDetailDialog
        items = [self.model.get(self.model.index(row, 0))
                 for row in range(self.model.rowCount())]
        items = [item for item in items if item is not None]
        # Live lanes can open an asset that the results filter hides.
        if not any(item.asset.asset_id == asset_id for item in items):
            items = list(self.model.analyses)
        live = (self._live_run_id is not None and not self.analysis_finished
                and self.live_lanes.run_id == self._live_run_id
                and self.live_lanes.generation == self._live_generation)
        modern = self.launch_workflow_version >= 3
        queue = None
        if modern and self.model.active_filter == "REVIEW":
            queue = tuple(r.asset.asset_id for r in items if r.status == "OK" and needs_review(r)
                          and r.quality_evidence.get("burst_v3", {}).get("state") != "PROVISIONAL")
        save_choice = self.set_manual_choice
        save_pair = None
        if modern:
            def review_scope():
                return (self._live_generation, self.source_folder, self.raw_folder, self.settings.source_mode)

            scope = review_scope()
            saved_run = self._active_catalog_run_id

            def save_choice(key, keep, *, single=False):
                # A live detail can retain its pressed action across the
                # commit of that same analysis generation to a new run ID.
                if (self._close_pending or scope != review_scope()
                        or (saved_run is not None and self._active_catalog_run_id != saved_run)):
                    return 0
                return self.set_manual_choice(key, keep, single=True) if single else self.set_manual_choice(key, keep)

            if saved_run is not None and self.analysis_finished:
                def save_pair(left, right):
                    if (self._close_pending or scope != review_scope()
                            or self._active_catalog_run_id != saved_run):
                        return 0
                    return self.keep_pair_as_merge_sources(left, right)
        dialog = PhotoDetailDialog(
            items, start_asset_id=asset_id, on_set_decision=save_choice, on_keep_pair=save_pair,
            on_keyboard_decision=(lambda key, keep: save_choice(key, keep, single=True)) if modern else None,
            review_model=self.model,
            keep_only_keyboard=modern, review_queue=queue,
            focus_issue=focus_issue, show_details=show_details, show_results=self.grid.show_results,
            require_source_verification=self._history_active or live,
            enable_prefetch=self.launch_workflow_version >= 3, parent=self
        )
        self.general_settings_dialog.apply_preview_background(dialog)
        previous = self._live_detail_dialog
        self._live_detail_dialog = dialog
        try:
            dialog.exec()
        finally:
            if self._live_detail_dialog is dialog:
                self._live_detail_dialog = previous
            if not dialog.has_pending_workers():
                dialog.deleteLater()
            else:
                # Dismissed overlays stay owned until both worker slots drain.
                dialog.workersDrained.connect(dialog.deleteLater)
                dialog.reject()

    def back_to_home(self) -> bool:
        """Return to source picker; retain durable history and all original files."""
        if self._active_workers():
            self.status_label.setText(
                "Đang có thao tác xử lý; hãy dừng và hoàn tất trước khi quay lại."
            )
            return False
        self._cancel_history_loading()
        self._discard_analysis_events()
        self._history_active=False
        if hasattr(self, "profiles"):
            self.profiles.clear_active_policy()
        self._active_catalog_run_id=None
        self._live_run_id=None
        self._selected_jpg = self._selected_raw = None
        self.source_folder=None
        self.raw_folder=None
        self.path_entry.clear()
        self._refresh_raw_source_label()
        self.model.replace([], reset_filters=True)
        self._preview_assets=[]
        self.preview_complete=False
        self.analysis_finished=False
        self.live_analyzed_count=0
        self.analyze_button.setEnabled(False)
        self.pause_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.progress_bar.setValue(progress_value(0.))
        self.phase_label.setText("Chọn ảnh nguồn")
        self.live_lanes.setVisible(False)
        self.status_label.setText("Chọn thư mục JPG/RAW hoặc mở lịch sử để tiếp tục.")
        self._refresh_counters()
        return True

    def _other_history_workers(self):
        return [w for w in self._active_workers() if w not in (self._history_load_worker, self._history_preview_worker)]

    def open_history(self):
        workers = self._other_history_workers() if self.launch_workflow_version >= 3 else self._active_workers()
        if workers:
            self.status_label.setText("Đợi tác vụ hiện tại kết thúc trước khi mở lịch sử.")
            return
        from .desktop.history_dialog import HistoryDialog
        dialog = HistoryDialog(self.session_catalog, self)
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            self.otis_actions.refresh_history()
            if accepted and dialog.selected_entry is not None:
                self.reopen_history_entry(dialog.selected_entry)
        finally:
            dialog.deleteLater()

    def reopen_history_entry(self, entry):
        if self.launch_workflow_version >= 3:
            if self._close_pending or self._other_history_workers():
                return
            self._cancel_history_loading()
            self._history_loading = True
            self._history_pending_entry = entry
            self.grid.set_history_loading(True)
            self.status_label.setText("Đang mở kết quả đã lưu...")
            self.otis_actions._refresh_gates()
            self._start_history_load()
            return
        if self._active_workers():
            self.status_label.setText("Đợi tác vụ hiện tại kết thúc trước khi mở lịch sử.")
            return
        try:
            entry, records, saved_settings = self.session_catalog.load_run_snapshot(
                entry.run_id,
            )
        except Exception as exc:
            self.last_error = f"SESSION_OPEN_FAILED:{type(exc).__name__}:{exc}"
            self.status_label.setText("Không mở được phiên đã lưu. Nguồn hiện tại được giữ lại.")
            return
        self._apply_history_snapshot(entry, records, saved_settings)

    def _apply_history_snapshot(self, entry, records, saved_settings):
        if self.task_manager.conflicts_read((entry.source_root, entry.raw_root)):
            self.status_label.setText("Nguồn đang có tác vụ ghi file. Hãy thử lại sau.")
            self._cancel_history_loading()
            self.otis_actions._refresh_gates()
            return
        self._discard_analysis_events()
        self.set_show_filter_results(False)
        self.live_lanes.setVisible(False)
        same_run = entry.run_id == self._active_catalog_run_id
        reset_exclusions = (not same_run
                            or getattr(saved_settings, "decision_policy", None) != getattr(self.settings, "decision_policy", None)
                            or {r.asset.asset_id: r.decision.revision for r in records}
                            != {r.asset.asset_id: r.decision.revision for r in self.model.analyses})
        self._active_catalog_run_id = entry.run_id
        # These diagnostics describe the current scan, never a different saved run.
        self._scan_diagnostics = []
        self._scan_retry_worker = None
        if entry.source_root is not None:
            self.source_folder = entry.source_root
            self.path_entry.setText(str(entry.source_root))
        else:
            self.source_folder = None
            self.path_entry.clear()
        self.raw_folder = entry.raw_root
        self.settings = saved_settings or replace(self.settings, source_mode=entry.source_mode, workflow_version=2,
                                                   decision_policy=None)
        if self.launch_workflow_version >= 3:
            if entry.source_mode == "RAW_ONLY":
                self._selected_jpg = None
                self._selected_raw = entry.raw_root or entry.source_root
            else:
                self._selected_jpg, self._selected_raw = entry.source_root, entry.raw_root
        blocked = self.mode.blockSignals(True)
        try:
            separate = self.launch_workflow_version >= 3 and entry.raw_root and entry.source_root
            self.mode.setCurrentIndex(1 if entry.source_mode == "RAW_ONLY" else 2 if separate else 0)
        finally:
            self.mode.blockSignals(blocked)
        self._refresh_raw_source_label()
        if not records:
            if hasattr(self, "profiles"):
                self.profiles.clear_active_policy()
            if self.launch_workflow_version >= 3:
                self._history_active = False
                self._cancel_history_loading()
                self._active_catalog_run_id = None
                self._resume_available = False
                self.model.replace([], reset_filters=True)
                self.preview_complete = self.analysis_finished = False
                self._preview_assets = []
                self.live_analyzed_count = 0
                self.pause_button.setEnabled(False)
                self.resume_button.setEnabled(False)
                self.cancel_button.setEnabled(False)
                self.progress_bar.setValue(progress_value(0.))
                self.phase_label.setText("Chọn ảnh nguồn")
                self._selection_changed()
                self.status_label.setText("Phiên cũ chưa lưu ảnh. Bấm Phân tích để quét lại nguồn.")
                return
            # Legacy catalog records predate durable per-photo snapshots.
            self.settings = replace(self.settings, workflow_version=2)
            self._refresh_source_preview()
            self.status_label.setText(
                "Phiên cũ không có dữ liệu ảnh lưu; đã quét lại nguồn."
            )
            return
        if (self.launch_workflow_version < 3 and self._history_preview_worker is not None
                and self._history_preview_worker.isRunning()):
            self.status_label.setText("Đang khôi phục ảnh trước đó.")
            return
        self._history_active = True
        self._history_stale_ids.clear()
        self.model.replace(records, reset_filters=True, reset_exclusions=reset_exclusions,
                           preserve_variant=same_run)
        if hasattr(self, "profiles"):
            self.profiles.set_active_policy(self.settings)
        self.live_progress.select_lane("ANY")
        self._preview_assets = [record.asset for record in records]
        self.preview_complete = True
        self.analysis_finished = True
        self.live_analyzed_count = len(records)
        self.progress_bar.setValue(progress_value(100.))
        self.transfer_button.setEnabled(True)
        self.phase_label.setText("Đã mở lại kết quả lưu trữ")
        self.analyze_button.setEnabled(True)
        self._refresh_counters(summary_note="")
        if self.launch_workflow_version >= 3:
            self._history_ready_emitted = False
            self._history_first_thumbnail = False
            self._history_terminal.clear()
            self._history_demand = ()
            self.grid.scrollToTop()
            self.grid.set_history_tracking(self._history_generation)
            # The snapshot is ready to browse. Leave mutation gates in place
            # until the first viewport is verified and painted.
            self.grid.set_history_loading(False)
            self.status_label.setText("Đang tải ảnh xem trước...")
            self.otis_actions._refresh_gates()
            return
        self._history_preview_worker = HistoryPreviewWorker(records, self)
        self._history_preview_worker.photo.connect(self._history_photo)
        self._history_preview_worker.stale.connect(self._history_stale)
        self._history_preview_worker.unavailable.connect(self._history_unavailable)
        self._history_preview_worker.start()
        if self.launch_workflow_version >= 3:
            self.otis_actions._refresh_gates()

    def _cancel_history_loading(self):
        self._history_generation += 1
        self._history_pending_entry = None
        self._history_loading = False
        self._history_demand = ()
        self._history_terminal.clear()
        self._history_ready_emitted = False
        self.grid.set_history_tracking(None)
        self.grid.set_history_loading(False)
        for worker in (self._history_load_worker, self._history_preview_worker):
            if worker is not None and worker.isRunning():
                worker.requestInterruption()

    def _start_history_load(self):
        if self._close_pending or self._history_load_worker is not None:
            return
        entry = self._history_pending_entry
        if entry is None:
            return
        self._history_pending_entry = None
        worker = HistoryLoadWorker(entry.run_id, self.session_catalog.db_path,
                                   self._history_generation, self)
        self._history_load_worker = worker
        worker.finished.connect(self._history_metadata_finished, Qt.ConnectionType.QueuedConnection)
        worker.start()

    @Slot()
    def _history_metadata_finished(self):
        worker = self.sender()
        if worker is not self._history_load_worker:
            return
        self._history_load_worker = None
        try:
            if self._close_pending or worker.generation != self._history_generation:
                return
            if worker.snapshot is None:
                self._history_loading = False
                self.grid.set_history_loading(False)
                self.last_error = "SESSION_OPEN_FAILED:" + str(worker.error)
                self.status_label.setText("Không mở được phiên đã lưu. Nguồn hiện tại được giữ lại.")
                if self._history_active:
                    self._history_ready_emitted = True
                    self.grid.set_history_tracking(self._history_generation)
                self.otis_actions._refresh_gates()
                return
            self.last_error = None
            from .diagnostics import timing
            timing.mark("HISTORY_METADATA", elapsed_ms=worker.elapsed_ms, count=len(worker.snapshot[1]))
            self._apply_history_snapshot(*worker.snapshot)
        finally:
            worker.deleteLater()
            self._start_history_load()

    @Slot(int, object)
    def _history_viewport_painted(self, generation, painted):
        if (self._close_pending or generation != self._history_generation or not self._history_active
                or self._history_load_worker is not None or self._history_pending_entry is not None):
            return
        # Partial repaint events can contain only changed cards. Use current
        # visible geometry to verify readiness across the whole viewport.
        painted_pixels = dict(painted)
        asset_ids = tuple(painted_pixels)
        view = self.grid.viewport().rect()
        self._history_demand = tuple(
            key for key in dict.fromkeys((*asset_ids, *self._history_demand))
            if view.intersects(self.grid.visualRect(self.model.visible_index(key)))
        )
        worker = self._history_preview_worker
        if (isinstance(worker, HistoryThumbnailWorker)
                and worker.generation == generation):
            worker.retain_visible(self._history_demand)
        missing = [key for key in self._history_demand
                   if key not in self._history_terminal
                   and (row := self.model.find(key)) is not None and not row.thumbnail_png]
        if missing:
            self._start_history_batch(missing)
        elif not self._history_ready_emitted and (asset_ids or self.model.rowCount() == 0):
            if any(key not in painted_pixels or (key not in self._history_terminal and not painted_pixels[key])
                   for key in self.grid.history_visible_ids()):
                self.grid.viewport().update()
                return
            self._history_ready_emitted = True
            self._history_loading = False
            self.grid.set_history_loading(False)
            self._refresh_counters(summary_note="")
            if self._history_stale_ids:
                self.status_label.setText(f"{len(self._history_stale_ids)} ảnh trong lịch sử đã đổi hoặc không đọc được. Bấm Phân tích để cập nhật.")
            self.history_ready.emit(self._active_catalog_run_id, generation)
            from .diagnostics import timing
            timing.mark("HISTORY_READY", run_id=self._active_catalog_run_id)

    def _start_history_batch(self, missing):
        if self._close_pending or self._history_preview_worker is not None:
            return
        rows = [self.model.find(key) for key in missing[:HistoryThumbnailWorker.MAX_BATCH]]
        worker = HistoryThumbnailWorker(self._active_catalog_run_id, self._history_generation,
                                        rows, self)
        self._history_preview_worker = worker
        worker.resultReady.connect(self._history_thumbnail_ready, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._history_batch_finished, Qt.ConnectionType.QueuedConnection)
        worker.start()

    @Slot(str, str, bytes)
    def _history_thumbnail_ready(self, asset_id, status, png):
        worker = self.sender()
        if (self._close_pending or not self._history_active
                or worker is not self._history_preview_worker or worker.is_cancelled()
                or worker.generation != self._history_generation
                or worker.run_id != self._active_catalog_run_id):
            return
        if status == "READY":
            self._history_photo(asset_id, png)
            if not self._history_first_thumbnail:
                self._history_first_thumbnail = True
                from .diagnostics import timing

                timing.mark("HISTORY_FIRST_THUMBNAIL", run_id=worker.run_id)
        elif status == "STALE":
            self._history_stale(asset_id)
        else:
            self._history_unavailable(asset_id)

    @Slot()
    def _history_batch_finished(self):
        worker = self.sender()
        if worker is not self._history_preview_worker:
            return
        self._history_preview_worker = None
        worker.deleteLater()
        if not self._close_pending:
            self.grid.viewport().update()
            self.otis_actions._refresh_gates()

    @Slot(str)
    def _history_unavailable(self, asset_id):
        if self._close_pending or not self._history_active or self.sender() is not self._history_preview_worker:
            return
        self._history_terminal.add(asset_id)
        self.grid.set_history_preview_status(asset_id, "UNAVAILABLE")

    @Slot(str,bytes)
    def _history_photo(self, asset_id: str, png: bytes):
        if not self._history_active:
            return
        sender = self.sender()
        if isinstance(sender, QThread) and sender is not self._history_preview_worker:
            return
        record = self.model.find(asset_id)
        if record is None:
            return
        record.thumbnail_png = png
        self.model.upsert(record, thumbnail_only=True)

    @Slot(str)
    def _history_stale(self, asset_id: str):
        if self._close_pending or not self._history_active:
            return
        sender = self.sender()
        if isinstance(sender, QThread) and sender is not self._history_preview_worker:
            return
        record = self.model.find(asset_id)
        if record is None:
            return
        # The archived decision, rank and durable snapshot remain unchanged.
        # Unbound current pixels must not be shown with older measured regions.
        record.thumbnail_png = b""
        record.face_regions = []
        record.face_evidence = {}
        record.face_count = 0
        record.eye_status = "UNKNOWN"
        if "METRICS_CACHE_STALE_REANALYZE" not in record.diagnostics:
            record.diagnostics.append("METRICS_CACHE_STALE_REANALYZE")
        self._history_stale_ids.add(asset_id)
        self._history_terminal.add(asset_id)
        self.grid.set_history_preview_status(asset_id, "STALE")
        self.model.upsert(record)
        self._refresh_issue_counts()
        self.otis_actions.mark_stale(record)
        self.status_label.setText(
            f"{len(self._history_stale_ids)} ảnh trong lịch sử đã đổi hoặc không đọc được. "
            "Bấm Phân tích để cập nhật kết quả."
        )

    def _verified_reclassification(self, draft, *, require_current_evidence=False):
        if self._history_loading:
            raise ValueError('HISTORY_LOADING')
        if self.task_manager.conflicts_read((self.source_folder, self.raw_folder)):
            raise ValueError("Nguồn đang có tác vụ ghi file.")
        if self._active_workers():
            raise ValueError("Hãy chờ tác vụ hiện tại hoàn tất trước khi áp dụng cài đặt.")
        from .desktop.reclassification_worker import ReclassificationWorker

        def identity():
            return (
                self._active_catalog_run_id, self.source_folder, self.raw_folder,
                self._live_generation, replace(self.settings),
                {row.asset.asset_id: row.decision.revision for row in self.model.analyses},
            )

        expected = identity()
        from .diagnostics.delivery_patch import fresh_cache_path, saved_fresh_token
        worker = ReclassificationWorker(
            self.model.analyses, settings=draft, parent=self,
            identity_cache_path=fresh_cache_path(self.session_store.root,saved_fresh_token(self.model.analyses)),
            require_current_evidence=require_current_evidence,
            source_scope=self._source_family_scope() if require_current_evidence else None,
        )
        _, updated = self._run_evidence_validation(worker)
        if updated is None:
            raise ValueError("Không thể kiểm tra dữ liệu: Không có kết quả.")
        if identity() != expected:
            raise ValueError("Phiên ảnh hoặc quyết định đã thay đổi. Hãy mở lại cài đặt.")
        return updated

    def _run_evidence_validation(self, worker):
        from .desktop.evidence_validation_dialog import EvidenceValidationDialog

        self._settings_worker = worker
        dialog = EvidenceValidationDialog(worker, self)
        loop = QEventLoop(self)
        outcome = {}

        def finish(kind, payload=None):
            outcome[kind] = payload
            dialog.done(QDialog.DialogCode.Accepted if kind == "completed"
                        else QDialog.DialogCode.Rejected)
            loop.quit()

        worker.completed.connect(lambda contexts: finish("completed", contexts))
        worker.failed.connect(lambda message: finish("failed", message))
        worker.cancelled.connect(lambda: finish("cancelled"))
        dialog.show()
        worker.start()
        # A separate local event loop keeps Qt responsive but waits for the
        # terminal signal even when a parent window is hidden during shutdown.
        loop.exec()
        updated = worker.updated_records
        evidence_unavailable = worker.evidence_unavailable
        worker.updated_records = None
        worker.contexts = None
        self._settings_worker = None
        worker.deleteLater()
        dialog.deleteLater()
        loop.deleteLater()
        if self._close_pending:
            raise ValueError("Ứng dụng đang đóng; chưa lưu thay đổi.")
        if "cancelled" in outcome:
            raise ValueError("Đã hủy kiểm tra dữ liệu; chưa lưu thay đổi.")
        if evidence_unavailable:
            raise SavedEvidenceUnavailable(str(outcome["failed"]))
        if "failed" in outcome:
            raise ValueError("Không thể kiểm tra dữ liệu: " + str(outcome["failed"]))
        return outcome.get("completed"), updated

    def refilter_saved_run(self) -> bool | None:
        """Return False for fresh analysis, None when the action was aborted."""
        run_id = self._active_catalog_run_id
        if run_id is None or not self.analysis_finished or not self.model.analyses:
            return False
        refilter_started = time.monotonic()
        preferences = self.session_store.load_settings()
        draft = replace(self.settings, learn_preferences=preferences.learn_preferences,
                        destination_root=preferences.destination_root)
        draft = self.profiles.configure_run(draft)
        from .diagnostics.delivery_patch import saved_fresh_token
        try:
            if saved_fresh_token(self.model.analyses):
                draft=replace(draft,learn_preferences=False,studio_pitch_deg=None)
            draft = self.session_catalog.preferences.studio.for_new_analysis(draft)
            self._commit_settings(draft, reclassify=True, prior_settings=preferences, require_current_evidence=True)
        except SavedEvidenceUnavailable as exc:
            self.status_label.setText(f"Cần phân tích lại. {exc}")
            return False
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.status_label.setText(f"Chưa lưu kết quả lọc lại. {exc}")
            return None
        self._refresh_counters(summary_note="Lọc lại từ phép đo đã lưu")
        if (self.launch_workflow_version >= 3 and run_id and self.analysis_finished
                and self._active_catalog_run_id == run_id):
            from .diagnostics import timing
            try:
                from uuid import uuid4
                trace_id = uuid4().hex
                folder = self.session_store.root / "diagnostics"
                folder.mkdir(parents=True, exist_ok=True)
                timing.mark_committed(folder / ("v9-refilter-" + trace_id + ".jsonl"),
                    kind="refilter", run_id=run_id, generation=self._live_generation,
                    trace_id=trace_id, records=self.model.analyses, settings=self.settings)
            except Exception:
                pass
            self._notify_committed_result("refilter", run_id, self.settings,
                                          elapsed_s=max(0, int(time.monotonic() - refilter_started)),
                                          folder=self._run_folder_name())
        return True

    def _run_folder_name(self):
        folder = self.source_folder or self.raw_folder
        return folder.name if folder is not None else None

    def _notify_committed_result(self, kind, run_id, settings, *, entry=None, elapsed_s=None, folder=None):
        from .storage.notification_snapshot import result_snapshot
        result = None
        try:
            result = result_snapshot(entry if entry is not None else self.session_catalog._entry(run_id), settings,
                                     elapsed_s=elapsed_s, folder=folder)
            if result is None:
                raise ValueError("NOTIFICATION_SNAPSHOT_INVALID")
        except Exception as exc:
            # A secondary notification must not reverse a durable result.
            self.task_manager.notificationWarning.emit(str(exc))
        self._task_finished(self.task_manager.notify(kind=kind, status="COMMITTED", run_id=run_id, result=result))

    def _commit_settings(self, draft, *, reclassify: bool, prior_settings=None,
                         require_current_evidence=False):
        scope_changed = draft.recursive_scan != self.settings.recursive_scan
        if scope_changed and require_current_evidence:
            raise SavedEvidenceUnavailable("Phạm vi quét đã thay đổi.")
        if scope_changed and self._active_workers():
            raise ValueError("Hãy chờ tác vụ hiện tại hoàn tất trước khi đổi phạm vi quét.")
        selected = {r.asset.asset_id for i in self.grid.selectedIndexes()
                    if (r := self.model.get(i)) is not None}
        updated = None
        revisions = {r.asset.asset_id: r.decision.revision for r in self.model.analyses}
        if reclassify and not scope_changed:
            updated = (self._verified_reclassification(draft, require_current_evidence=True)
                       if require_current_evidence else self._verified_reclassification(draft))
            for record in updated:
                prior = self.model.find(record.asset.asset_id)
                # A new verified policy/evidence snapshot invalidates concurrent
                # old-window review commands even if the KEEP value is unchanged.
                record.decision.revision = prior.decision.revision + 1
        with atomic_write(self.session_catalog.connection):
            if prior_settings is not None and self.session_store.load_settings() != prior_settings:
                raise ValueError("Cài đặt đã thay đổi. Hãy đóng và mở lại cài đặt.")

            if self._active_catalog_run_id is not None and not scope_changed:
                entry = self.session_catalog._entry(self._active_catalog_run_id)
                if ((entry.source_root, entry.raw_root, entry.source_mode)
                        != (self.source_folder, self.raw_folder, self.settings.source_mode)):
                    raise ValueError("Nguồn của phiên đã được nối lại hoặc thay đổi. Hãy mở lại lịch sử.")
            from .diagnostics.delivery_patch import saved_fresh_token
            global_draft=draft
            if self._active_catalog_run_id is not None and saved_fresh_token(self.model.analyses):
                # Isolated run disables learned history locally, not the global preference.
                prior_global=self.session_store.load_settings()
                global_draft=replace(draft,learn_preferences=prior_global.learn_preferences,
                                     studio_pitch_deg=prior_global.studio_pitch_deg)
            if not self.session_store.save_settings(global_draft):
                raise OSError("Vui lòng kiểm tra quyền ghi và thử lại.")
            if self._active_catalog_run_id is not None and not scope_changed:
                if updated is not None:
                    self.session_catalog.update_decisions(self._active_catalog_run_id, updated,
                                                          expected_revisions=revisions, persist_analysis=True)
                self.session_catalog.update_run_settings(self._active_catalog_run_id, draft)
        self.settings = draft
        if scope_changed:
            self._refresh_source_preview()
            return
        if updated is not None:
            self.model.replace(updated, reset_exclusions=True, preserve_variant=True)
            if hasattr(self, "profiles") and self._active_catalog_run_id is not None:
                self.profiles.set_active_policy(draft)
            self._refilter_preserving_selection(selected)
            self._refresh_counters()
            self.grid.viewport().update()

    def open_settings(self):
        if hasattr(self, "profiles"):
            return self.profiles.edit()
        prior = self.session_store.load_settings()
        def save(draft):
            self._commit_settings(draft, reclassify=self.analysis_finished, prior_settings=prior)
        dialog = SettingsDialog(self.settings, self, commit=save)
        dialog.recursive_scan.setEnabled(not self._active_workers())
        if dialog.exec() == QDialog.DialogCode.Accepted:
            stale = sum("METRICS_CACHE_STALE_REANALYZE" in row.diagnostics
                        for row in self.model.analyses)
            if stale:
                self.status_label.setText(
                    f"Đã lưu cấu hình. {stale} ảnh cần phân tích lại vì nguồn hoặc mô hình đã đổi."
                )
            elif self.analysis_finished:
                self._refresh_counters(summary_note="Đã áp dụng cấu hình.")
            else:
                self.status_label.setText("Đã lưu cấu hình. Bấm Phân tích để áp dụng.")

    def open_recovery(self, *, album_only=False):
        if self._active_workers():
            self.status_label.setText("Chờ tác vụ hiện tại hoàn tất trước khi mở khôi phục.")
            return
        from .desktop.transfer_dialog import TransferPlanDialog
        scope = self._return_roots() if album_only else None
        if album_only and scope[0] is None:
            return
        dialog = TransferPlanDialog(
            source_root=None, records=[], app_data_dir=self.session_store.root,
            return_album=scope, parent=self,
            task_manager=self.task_manager if self.launch_workflow_version >= 3 else None)
        self._exec_transfer_dialog(dialog)

    def save_destination_root(self, destination: Path | None):
        if destination is not None:
            if not destination.is_absolute():
                raise ValueError("Hãy chọn đường dẫn đầy đủ cho thư mục xuất ảnh.")
            if not destination.is_dir():
                raise ValueError("Không tìm thấy thư mục xuất ảnh. Hãy chọn một thư mục có sẵn.")
        with atomic_write(self.session_catalog.connection):
            current = self.session_store.load_settings()
            if not self.session_store.save_settings(replace(current, destination_root=destination)):
                raise OSError("Không thể lưu thư mục xuất ảnh. Hãy kiểm tra quyền ghi cài đặt.")

    def open_transfer(self):
        if self._history_loading:
            return
        if not self.analysis_finished or (self.source_folder is None and self.raw_folder is None):
            self._transfer_blocked()
            return
        if not self.otis_actions.can_transfer():
            return
        from .desktop.transfer_dialog import TransferPlanDialog
        from .desktop.review_filters import eligible_keep_ids
        destination = self.session_store.load_settings().destination_root
        excluded = self.model.excluded_keep_keys
        expected_ids = eligible_keep_ids(self.model.filter_index, excluded) if excluded else None

        def validate_keep_scope(records):
            if self.model.excluded_keep_keys != excluded:
                raise ValueError("Tag xuất ảnh đã thay đổi. Hãy đóng và mở lại kế hoạch sao chép.")
            if any(record_outcome(row) is True and self.otis_actions._is_stale(row)
                   for collection in (records, self.model.analyses) for row in collection):
                raise ValueError("Có ảnh Đạt đã thay đổi. Hãy phân tích lại trước khi chuyển.")

        dialog = TransferPlanDialog(
            source_root=self.source_folder or self.raw_folder,
            raw_root=self.raw_folder if self.source_folder is not None else None,
            records=list(self.model.analyses),
            app_data_dir=self.session_store.root,
            run_id=self._active_catalog_run_id,
            records_provider=lambda run_id=self._active_catalog_run_id: self._current_transfer_records(run_id),
            keep_excluded_keys=excluded, expected_keep_ids=expected_ids,
            keep_scope_validator=validate_keep_scope if excluded else None,
            settings=replace(self.settings, destination_root=destination),
            parent=self,
            task_manager=self.task_manager if self.launch_workflow_version >= 3 else None,
        )
        self._exec_transfer_dialog(dialog)

    def _exec_transfer_dialog(self, dialog):
        self._transfer_dialog = dialog
        try:
            dialog.exec()
        finally:
            self._transfer_dialog = None
            dialog.deleteLater()
            if not self._close_pending:
                self.otis_actions.refresh_recovery()

    @Slot(str)
    def _notification_warning(self, message):
        if not self._close_pending:
            self.status_label.setText("Không lưu được thông báo: " + message)

    @Slot(dict)
    def _task_finished(self, event):
        from .desktop.background_tasks import notification_text
        self.notification_bell.refresh()
        if not self._close_pending:
            # v11.18 PD-08: flash the taskbar when the app is minimised or behind.
            QApplication.alert(self)
            self.notification_toast.show_notice(notification_text(event),
                                                lambda row=dict(event): self._activate_notification(row))
            self.otis_actions.refresh_recovery()
        elif self._close_after_tasks:
            self._complete_shutdown_if_idle()

    @Slot(dict)
    def _activate_notification(self, event):
        if self._close_pending:
            return
        still_present = True
        if event.get("id") is not None:
            still_present = self.task_manager.mark_read(event["id"], event.get("created_utc"))
        self.notification_bell.refresh()
        if still_present is False:
            return
        if event.get("status") != "COMMITTED":
            from .desktop.background_tasks import notification_text
            self.status_label.setText(notification_text(event))
            return
        if event.get("kind") == "copy":
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            from .transfers.preflight import _reject_reparse
            dest = event.get("dest")
            try:
                if not dest:
                    raise ValueError("MISSING_DEST")
                path = Path(dest)
                _reject_reparse(path)
                if not path.is_dir():
                    raise ValueError("MISSING_DEST")
            except (OSError, ValueError):
                self.status_label.setText("Thư mục đích không còn.")
                return
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                self.status_label.setText("Không thể mở thư mục đích.")
        elif event.get("kind") in ("analysis", "refilter"):
            try:
                entry = self.session_catalog._entry(event.get("run_id"))
            except ValueError:
                self.status_label.setText("Phiên này không còn trong lịch sử.")
                return
            if any(p is not None and not p.is_dir() for p in (entry.source_root, entry.raw_root)):
                self.status_label.setText("Thiếu nguồn ảnh của phiên. Hãy nối lại trong lịch sử.")
                return
            self.reopen_history_entry(entry)

    def _current_transfer_records(self, run_id):
        if (not run_id or self._active_catalog_run_id != run_id or not self.analysis_finished):
            raise ValueError("Phiên ảnh đã thay đổi. Hãy mở lại kế hoạch sao chép.")
        entry, records, _ = self.session_catalog.load_run_snapshot(run_id)
        if (entry.source_root, entry.raw_root, entry.source_mode) != (
                self.source_folder, self.raw_folder, self.settings.source_mode):
            raise ValueError("Thư mục nguồn đã thay đổi. Hãy mở lại kế hoạch sao chép.")
        return list(records)

    def _transfer_blocked(self):
        QMessageBox.information(
            self, "Sao chép ảnh", "Hãy hoàn tất phân tích và lưu phiên trước khi sao chép ảnh."
        )

    def cancel_analysis(self):
        """Cancel without marking run as completed, even with queued signals."""
        self._notify_stopped()
        worker = self._analysis_worker
        if worker is not None and worker.isRunning():
            self._analysis_stopping = True
            self._stop_requested_at = time.monotonic()
            path = getattr(worker, "trace_path", None)
            if path is not None:
                from .diagnostics import timing
                done, total = self._stop_progress_counts()
                with timing.run_log(path):
                    timing.mark("ANALYSIS_CANCEL_REQUESTED", analyzed=done, total=total)
        self._resume_available = True
        self._source_refresh_timer.stop()
        self.live_progress.phase(RunPhase.STOPPED)
        self._render_live_updates(force=True)
        self._discard_analysis_events()
        self.pause_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.analysis_finished = False
        self._refresh_counters()
        self.live_lanes.hide()
        if hasattr(self, "profiles"):
            self.profiles.finish_running_policy()
        self.status_label.setText("Đang dừng… (chờ ảnh đang xử lý). Có thể bấm Phân tích, app sẽ tự chạy khi dừng xong.")
        self._analysis_idle()

    def _stop_progress_counts(self):
        try:
            return int(self.live_progress.analyzed), self.live_progress.total
        except (TypeError, ValueError):
            return 0, None

    def _notify_stopped(self):
        """v11.18 PD-09: one bell entry per Stop, with run time and progress."""
        worker = self._analysis_worker
        if (self.launch_workflow_version < 3 or worker is None or not worker.isRunning()
                or self._close_pending):
            return
        from .desktop.elapsed_text import format_elapsed
        parts = []
        elapsed = self._run_clock_seconds()
        if elapsed is not None:
            parts.append("sau " + format_elapsed(elapsed))
        done, total = self._stop_progress_counts()
        if total:
            parts.append(f"{done:,}/{total:,} ảnh".replace(",", "."))
        self._task_finished(self.task_manager.notify(kind="analysis", status="CANCELLED", run_id=None,
                                                     diagnostic=" · ".join(parts)))

    def pause_analysis(self):
        if self._analysis_worker is not None and self._analysis_worker.isRunning():
            self._analysis_worker.pause()
            self._render_live_updates(force=True)
            self.pause_button.setEnabled(False)
            self.resume_button.setEnabled(True)
            self.status_label.setText("Đã yêu cầu tạm dừng. Phép đo đang chạy sẽ được chốt trước khi dừng.")

    def resume_analysis(self):
        if self._analysis_worker is not None and self._analysis_worker.isRunning():
            self._analysis_worker.resume()
            self.resume_button.setEnabled(False)
            self.pause_button.setEnabled(True)
            self._render_live_updates(force=True)
            self.status_label.setText("Đang tiếp tục phân tích…")
        elif self._resume_available:
            self.retry_analysis()

    def _active_workers(self, *, include_source_card=False) -> list[QThread]:
        workers = [worker for worker in (self._preview_worker, self._analysis_worker, self._settings_worker,
                                         self._live_preview_worker)
                   if worker is not None and (worker.isRunning() or getattr(worker, "awaiting_result", False))]
        if include_source_card and self._card_worker is not None and self._card_worker.isRunning():
            workers.append(self._card_worker)
        transfer = getattr(self._transfer_dialog, "copy_worker", None)
        if transfer is not None and transfer.isRunning():
            workers.append(transfer)
        if self._history_load_worker is not None:
            workers.append(self._history_load_worker)
        history = self._history_preview_worker
        if history is not None and (isinstance(history, HistoryThumbnailWorker) or history.isRunning()):
            workers.append(history)
        # A dismissed viewer remains owned until its queued finish slots run.
        # isRunning() alone would miss a native return before GUI delivery.
        from .desktop.detail_dialog import PhotoDetailDialog
        dialogs = (self.findChildren(PhotoDetailDialog) if include_source_card
                   else [self._live_detail_dialog])
        for dialog in dialogs:
            for name in ("_verified_worker", "_prefetch_worker"):
                worker = getattr(dialog, name, None)
                if worker is not None and worker not in workers:
                    workers.append(worker)
        return workers

    def _complete_shutdown_if_idle(self):
        """Re-enter close only when every worker has finished in its own thread."""
        if (self._close_pending and not self.task_manager.running()
                and not self._active_workers(include_source_card=True)):
            self._shutdown_poll.stop()
            self.close()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_compact_layout"):
            self._compact_layout.update_width(event.size().width())
        if hasattr(self, "notification_toast") and self.notification_toast.isVisible():
            self.notification_toast.reposition()

    def closeEvent(self, event):
        self._close_pending = True
        self.otis_actions.folders.shutdown()
        self._shell_state.shutdown()
        self.otis_actions.gate_timer.stop()
        self.otis_actions.model_update.stop()
        self._cancel_history_loading()
        self.task_manager.stop_accepting()
        copying = self.task_manager.running()
        if copying:
            self._close_after_tasks = True
            self.notification_toast.show_notice("COPY đang chạy nền. Ứng dụng sẽ đóng khi COPY xong.")
        else:
            self.notification_toast.dismiss()
        self._cancel_live_preview()
        if self._live_detail_dialog is not None:
            self._live_detail_dialog.reject()
        self._source_refresh_timer.stop()
        self._live_render_timer.stop()
        workers = self._active_workers(include_source_card=True)
        if workers or copying:
            # Closing while an image/model is being processed must not leave
            # the PyInstaller child running behind a blocking QMessageBox.
            self._close_pending = True
            for worker in workers:
                dialog = self._transfer_dialog
                if (getattr(dialog, "_recovery_reservation", None) is not None
                        and worker is getattr(dialog, "copy_worker", None)):
                    continue
                if hasattr(worker, "cancel_token"):
                    worker.cancel_token.cancel()
                worker.requestInterruption()
            self.status_label.setText("Đang dừng xử lý để đóng ứng dụng…")
            if not self._shutdown_poll.isActive():
                self._shutdown_poll.start()
            event.ignore()
            return
        self._shutdown_poll.stop()
        self._live_render_timer.stop()
        if not self._review_history_closed:
            self.review_history.close()
            self.session_catalog.close()
            self._review_history_closed = True
        super().closeEvent(event)


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    from .desktop.brand import install_application_icon
    install_application_icon(app)
    app.setStyle("Fusion")
    window = MainWindow(workflow_version=3)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
