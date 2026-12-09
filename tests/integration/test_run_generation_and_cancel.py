"""CM06: strictly scoped run progress, pause/resume/cancel, stale event exclusion."""
from pathlib import Path
from otis_culling.domain.contracts import RunState, SourceRoot, SourceRoots
from otis_culling.domain.settings import CullingSettings
from otis_culling.storage.repository import ProjectRepository
from otis_culling.workflows.events import AppEvent, RunPhase
from otis_culling.workflows.run_controller import RunController


def _make(tmp_path):
    root = tmp_path / "jpg"
    root.mkdir()
    repo = ProjectRepository.open(tmp_path / "db" / "sessions.db")
    ctrl = RunController(repo)
    roots = SourceRoots(jpg_root=SourceRoot("root",root,"JPG"))
    return ctrl,repo,roots


def test_generation_stale_event_ignored_and_progress_never_100_early(tmp_path):
    ctrl,repo,roots = _make(tmp_path)
    try:
        first = ctrl.start(roots, CullingSettings())
        second = ctrl.start(roots, CullingSettings())
        assert second.generation > first.generation
        events = []
        ctrl.subscribe(second.run_id,events.append)
        stale = AppEvent(first.run_id,first.generation,0,RunPhase.ANALYZING,1,10,{})
        assert not ctrl.ingest(second.run_id,stale)
        assert events == []
        real = AppEvent(second.run_id,second.generation,0,RunPhase.ANALYZING,1,10,{"asset_id":"a"})
        assert ctrl.ingest(second.run_id,real)
        assert ctrl.progress(second.run_id) == (1,10)
        assert ctrl.state(second.run_id) == RunState.ANALYZING
        assert ctrl.pause(second.run_id) == RunState.PAUSED
        assert ctrl.cancel(second.run_id) == RunState.CANCELLED
        assert ctrl.progress(second.run_id) == (1,10)
        assert not ctrl.ingest(second.run_id,real)
        assert len(events) == 1
    finally:
        repo.close()


def test_pause_resume_and_finishing_requires_explicit_group_complete(tmp_path):
    ctrl,repo,roots = _make(tmp_path)
    try:
        run = ctrl.start(roots,CullingSettings())
        assert ctrl.pause(run.run_id) == RunState.PAUSED
        assert ctrl.pause(run.run_id) == RunState.PAUSED
        assert ctrl.resume(run.run_id) == RunState.SCANNING
        assert ctrl.ingest(run.run_id, AppEvent(run.run_id, run.generation,0, RunPhase.ANALYZING,5,5,{}))
        assert ctrl.state(run.run_id) == RunState.ANALYZING
        assert ctrl.complete(run.run_id) == RunState.ANALYZING
        assert ctrl.ingest(run.run_id, AppEvent(
            run.run_id, run.generation, 0, RunPhase.GROUPING, 5, 5, {}
        ))
        assert ctrl.complete(run.run_id) == RunState.READY_FOR_REVIEW
        assert ctrl.state(run.run_id) == RunState.READY_FOR_REVIEW
    finally:
        repo.close()
