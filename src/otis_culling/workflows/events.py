"""CM06 run-scoped progress events."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from threading import Lock, get_ident
from time import monotonic
from typing import Any


class RunPhase(StrEnum):
    INITIALIZING = "INITIALIZING"
    SCANNING = "SCANNING"
    ANALYZING = "ANALYZING"
    GROUPING = "GROUPING"
    SAVING = "SAVING"
    COMPLETE = "COMPLETE"
    FAILED = "FAILED"
    STOPPED = "STOPPED"


@dataclass(frozen=True)
class AppEvent:
    run_id: str
    generation: int
    revision: int
    phase: RunPhase
    completed: int
    total: int
    payload: dict[str, Any] = field(default_factory=dict)


class ActivePipelineClock:
    """Active wall time. Only overlapping cooperative waits stop the clock."""

    def __init__(self, clock=monotonic):
        self._clock = clock
        self._origin = clock()
        self._workers = {}
        self._wait_started = None
        self._paused_seconds = 0.
        self._lock = Lock()

    def _refresh_wait(self):
        paused = bool(self._workers) and all(self._workers.values())
        if paused and self._wait_started is None:
            self._wait_started = self._clock()
        elif not paused and self._wait_started is not None:
            self._paused_seconds += self._clock() - self._wait_started
            self._wait_started = None

    def join(self, worker):
        with self._lock:
            self._workers[worker] = False
            self._refresh_wait()

    def leave(self, worker):
        with self._lock:
            self._workers.pop(worker, None)
            self._refresh_wait()

    def set_waiting(self, worker, waiting):
        with self._lock:
            if worker in self._workers:
                self._workers[worker] = waiting
                self._refresh_wait()

    def now(self):
        with self._lock:
            end = self._wait_started if self._wait_started is not None else self._clock()
            return end - self._origin - self._paused_seconds

    @contextmanager
    def participant(self):
        worker = get_ident()
        self.join(worker)
        try:
            yield
        finally:
            self.leave(worker)

    @contextmanager
    def waiting(self):
        worker = get_ident()
        self.set_waiting(worker, True)
        try:
            yield
        finally:
            self.set_waiting(worker, False)


def progress_outcome(record):
    """Classify processing results before applying a photographer's decision."""
    quality = record.quality_evidence
    if (record.asset.pair_conflict or quality.get("source_requires_reanalysis")
            or "PAIR_CONFLICT" in record.decision.issues
            or any("SOURCE_CHANGED_DURING_ANALYSIS" in item
                   or item.startswith(("IMAGE_READ_FAILED:FileNotFoundError:", "IMAGE_READ_FAILED:PermissionError:"))
                   for item in record.diagnostics)):
        return "SOURCE_ERROR"
    if (record.status != "OK" or record.phash is None
            or quality.get("raw_evidence_v5", {}).get("state") == "FAILED"
            or quality.get("policy_result", {}).get("action") == "technical"
            or "FACE_CHECK_UNAVAILABLE" in record.decision.issues):
        return "TECHNICAL"
    return "VALID"
