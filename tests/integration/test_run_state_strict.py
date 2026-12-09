"""CM06: strict phase completion and restoring paused phase."""
from otis_culling.domain.contracts import RunState
from otis_culling.domain.settings import CullingSettings
from otis_culling.workflows.events import AppEvent,RunPhase
from otis_culling.workflows.run_controller import RunController
from otis_culling.storage.repository import ProjectRepository
from otis_culling.domain.contracts import SourceRoot,SourceRoots


def _new(tmp_path):
    source=tmp_path/"source";source.mkdir()
    repo=ProjectRepository.open(tmp_path/"app"/"sessions.db")
    ctrl=RunController(repo)
    run=ctrl.start(SourceRoots(jpg_root=SourceRoot("root",source,"JPG")),CullingSettings())
    return ctrl,repo,run


def test_complete_requires_group_finalization_and_true_completed_count(tmp_path):
    ctrl,repo,run=_new(tmp_path)
    try:
        assert ctrl.complete(run.run_id)==RunState.SCANNING
        assert ctrl.ingest(run.run_id,AppEvent(
            run.run_id,run.generation,0,RunPhase.ANALYZING,1,2,{}
        ))
        assert ctrl.complete(run.run_id)==RunState.ANALYZING
        assert ctrl.pause(run.run_id)==RunState.PAUSED
        assert ctrl.resume(run.run_id)==RunState.ANALYZING
        assert ctrl.ingest(run.run_id,AppEvent(
            run.run_id,run.generation,0,RunPhase.ANALYZING,2,2,{}
        ))
        assert ctrl.complete(run.run_id)==RunState.ANALYZING
        assert ctrl.ingest(run.run_id,AppEvent(
            run.run_id,run.generation,0,RunPhase.GROUPING,2,2,{}
        ))
        assert ctrl.complete(run.run_id)==RunState.READY_FOR_REVIEW
        assert not ctrl.ingest(run.run_id,AppEvent(
            run.run_id,run.generation,0,RunPhase.ANALYZING,2,2,{}
        ))
    finally:
        repo.close()


def test_incomplete_group_event_cannot_advance_to_complete(tmp_path):
    ctrl,repo,run=_new(tmp_path)
    try:
        assert ctrl.ingest(run.run_id,AppEvent(
            run.run_id,run.generation,0,RunPhase.ANALYZING,1,5,{}
        ))
        assert not ctrl.ingest(run.run_id,AppEvent(
            run.run_id,run.generation,0,RunPhase.GROUPING,1,5,{}
        ))
        assert ctrl.state(run.run_id)==RunState.ANALYZING
        assert ctrl.complete(run.run_id)==RunState.ANALYZING
    finally:
        repo.close()
