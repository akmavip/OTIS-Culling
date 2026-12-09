"""CM06: revision/generation guarded run state transitions."""
from __future__ import annotations

from dataclasses import replace
from threading import RLock
from typing import Callable

from ..domain.contracts import CullingRun, RunState, SourceRoots
from ..domain.settings import CullingSettings
from ..storage.repository import ProjectRepository
from .cancel import CancelToken
from .events import AppEvent, RunPhase


class RunController:
    """Run owners enqueue events on the UI thread; no worker writes SQLite."""

    def __init__(self, repository: ProjectRepository):
        self.repo = repository
        self._lock = RLock()
        self._project_id: str | None = None
        self._runs: dict[str, CullingRun] = {}
        self._state: dict[str, RunState] = {}
        self._progress: dict[str, tuple[int, int]] = {}
        self._subscribers: dict[str, list[Callable[[AppEvent], None]]] = {}
        self._tokens: dict[str, CancelToken] = {}
        self._paused_from: dict[str, RunState] = {}

    def start(self, roots: SourceRoots, settings: CullingSettings) -> CullingRun:
        with self._lock:
            if self._project_id is None:
                run = self.repo.create_run(roots, settings)
                self._project_id = run.project_id
                generation = 1
            else:
                generation = max((r.generation for r in self._runs.values()), default=0) + 1
                run = self.repo.create_run(roots, settings, project_id=self._project_id)
                with self.repo._write() as db:
                    db.execute("UPDATE runs SET generation=? WHERE run_id=?",
                               (generation, run.run_id))
                run = replace(run, generation=generation)
            self._runs[run.run_id] = run
            self._state[run.run_id] = RunState.SCANNING
            self._progress[run.run_id] = (0, 0)
            self._tokens[run.run_id] = CancelToken()
            self._set_state(run.run_id, RunState.SCANNING)
            return run

    def _set_state(self, run_id: str, state: RunState):
        self._state[run_id] = state
        with self.repo._write() as db:
            db.execute("UPDATE runs SET state=? WHERE run_id=?", (state.value, run_id))

    def state(self, run_id: str) -> RunState:
        return self._state[run_id]

    def progress(self, run_id: str) -> tuple[int, int]:
        return self._progress[run_id]

    def token(self, run_id: str) -> CancelToken:
        return self._tokens[run_id]

    def subscribe(self, run_id: str, callback: Callable[[AppEvent], None]):
        self._subscribers.setdefault(run_id, []).append(callback)

    def ingest(self, run_id: str, event: AppEvent) -> bool:
        with self._lock:
            if run_id not in self._runs or event.run_id != run_id:
                return False
            run = self._runs[run_id]
            if event.generation != run.generation or event.revision != self.repo._version(run_id):
                return False
            if self._state[run_id] in (RunState.CANCELLED, RunState.FAILED,
                                      RunState.COMPLETED, RunState.READY_FOR_REVIEW,
                                      RunState.PAUSED):
                return False
            if event.total < 0 or event.completed < 0 or event.completed > event.total:
                return False
            if (event.phase == RunPhase.GROUPING and
                    (event.completed != event.total or
                     self._state[run_id] not in (RunState.ANALYZING, RunState.GROUPING))):
                return False
            if (self._state[run_id] == RunState.GROUPING and
                    event.phase != RunPhase.GROUPING):
                return False
            previous = self._progress[run_id]
            if previous[1] == event.total and event.completed < previous[0]:
                return False
            self._progress[run_id] = (event.completed, event.total)
            self._set_state(run_id, RunState(event.phase.value))
            for callback in tuple(self._subscribers.get(run_id, ())):
                callback(event)
            return True

    def pause(self, run_id: str) -> RunState:
        with self._lock:
            current = self.state(run_id)
            if current == RunState.PAUSED:
                return current
            if current in (RunState.CANCELLED, RunState.COMPLETED, RunState.READY_FOR_REVIEW):
                return current
            self._paused_from[run_id] = current
            self._tokens[run_id].pause()
            self._set_state(run_id, RunState.PAUSED)
            return RunState.PAUSED

    def resume(self, run_id: str) -> RunState:
        with self._lock:
            if self.state(run_id) != RunState.PAUSED:
                return self.state(run_id)
            self._tokens[run_id].resume()
            restored=self._paused_from.pop(run_id,RunState.SCANNING)
            self._set_state(run_id, restored)
            return restored

    def cancel(self, run_id: str) -> RunState:
        with self._lock:
            current = self.state(run_id)
            if current in (RunState.COMPLETED, RunState.READY_FOR_REVIEW,
                           RunState.CANCELLED):
                return current
            self._tokens[run_id].cancel()
            self._set_state(run_id, RunState.CANCELLED)
            return RunState.CANCELLED

    def complete(self, run_id: str) -> RunState:
        with self._lock:
            if self.state(run_id) != RunState.GROUPING:
                return self.state(run_id)
            completed,total=self._progress[run_id]
            if completed != total:
                return self.state(run_id)
            self._set_state(run_id, RunState.READY_FOR_REVIEW)
            return RunState.READY_FOR_REVIEW
