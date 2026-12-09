"""Worker-owned history metadata and viewport thumbnails."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from time import perf_counter

from PySide6.QtCore import QThread, Signal

from ..media.thumbnail_service import ThumbnailService
from ..sources.fingerprints import FingerprintCancelled
from ..storage.session_catalog import SessionCatalog
from ..workflows.cancel import CancelToken


class HistoryLoadWorker(QThread):
    def __init__(self, run_id, catalog_path, generation, parent=None):
        super().__init__(parent)
        self.setObjectName("historyMetadataLoad")
        self.run_id = run_id
        self.catalog_path = Path(catalog_path)
        self.generation = generation
        self.snapshot = None
        self.error = None
        self.elapsed_ms = None

    def run(self):
        start = perf_counter()
        try:
            self.snapshot = SessionCatalog.load_run_snapshot_readonly(
                self.catalog_path, self.run_id, should_cancel=self.isInterruptionRequested)
        except FingerprintCancelled:
            return
        except Exception as exc:
            self.error = f"{type(exc).__name__}:{exc}"
        finally:
            self.elapsed_ms = (perf_counter() - start) * 1000


class HistoryThumbnailWorker(QThread):
    """Own at most two viewport reads and emit each result independently."""
    MAX_BATCH = 2
    resultReady = Signal(str, str, bytes)

    def __init__(self, run_id, generation, records, parent=None):
        super().__init__(parent)
        self.setObjectName("historyViewportThumbnails")
        self.run_id = run_id
        self.generation = generation
        if len(records) > self.MAX_BATCH:
            raise ValueError("HISTORY_BATCH_TOO_LARGE")
        self.records = tuple(replace(row, asset=replace(row.asset),
                                     source_fingerprints=deepcopy(row.source_fingerprints))
                             for row in records)
        self._cancelled = CancelToken()
        self._tokens = {row.asset.asset_id: CancelToken() for row in self.records}

    def retain_visible(self, asset_ids):
        for key, token in self._tokens.items():
            if key not in asset_ids:
                token.cancel()

    def requestInterruption(self):
        self._cancelled.cancel()
        self.retain_visible(())
        super().requestInterruption()

    def is_cancelled(self):
        return self._cancelled.is_cancelled()

    def run(self):
        if self.is_cancelled() or not self.records:
            return
        service = ThumbnailService()
        with ThreadPoolExecutor(max_workers=len(self.records), thread_name_prefix="history-thumb") as pool:
            jobs = {
                pool.submit(service.get_verified, row, cancel=self._tokens[row.asset.asset_id]): row.asset.asset_id
                for row in self.records
            }
            for job in as_completed(jobs):
                if self.is_cancelled():
                    return
                asset_id = jobs[job]
                if self._tokens[asset_id].is_cancelled():
                    continue
                try:
                    result = job.result()
                    status = "READY" if result.png else (
                        "STALE" if result.diagnostic == "SOURCE_STALE" else "UNAVAILABLE"
                    )
                    png = result.png or b""
                except FingerprintCancelled:
                    continue
                except Exception:
                    status, png = "UNAVAILABLE", b""
                if not self._tokens[asset_id].is_cancelled():
                    self.resultReady.emit(asset_id, status, png)
