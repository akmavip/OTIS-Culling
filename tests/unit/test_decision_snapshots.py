"""CM05: persistent manual decisions, issue unions, undo/redo and revision guards."""
from __future__ import annotations

from pathlib import Path

import pytest

from otis_culling.domain.contracts import (
    DecisionRecord, DecisionValue, SourceRoot, SourceRoots,
)
from otis_culling.domain.settings import CullingSettings
from otis_culling.storage.repository import ProjectRepository, StaleRevisionError


def _service(repo):
    from otis_culling.domain.decision_engine import DecisionService
    return DecisionService(repo)


def _project(tmp_path, assets=("a", "b")):
    root=tmp_path/"photos"
    root.mkdir()
    repo=ProjectRepository.open(tmp_path/"database"/"projects.db")
    run=repo.create_run(
        SourceRoots(jpg_root=SourceRoot("jpg-root",root,"JPG")),
        CullingSettings(),
    )
    for name in assets:
        path=root/f"{name}.jpg";path.write_bytes(("synthetic-"+name).encode())
        repo.register_asset(run.run_id,name,"jpg-root",path.name,path)
    return repo,run,root


def test_manual_keep_wins_over_auto_and_preserves_all_issue_tags(tmp_path):
    repo,run,_=_project(tmp_path,("a",))
    try:
        repo.store_decision(
            DecisionRecord(
                run_id=run.run_id,asset_id="a",
                auto_decision=DecisionValue.REJECT,
                issues=frozenset({"EYES_CLOSED","DUPLICATE"}),
                reason_codes=("eye-evidence","group-23"),
            ),expected_revision=0,
        )
        service=_service(repo)
        snapshot=service.override(
            run.run_id,"a",DecisionValue.KEEP,
            reason="USER_REVIEW",expected_revision=1,
        )
        assert snapshot.revision==2
        assert (snapshot.keep_count,snapshot.reject_count,snapshot.pending_count)==(1,0,0)
        assert snapshot.issue_counts=={"EYES_CLOSED":1,"DUPLICATE":1}
        assert snapshot.decisions[0].manual_override==DecisionValue.KEEP
        assert snapshot.decisions[0].auto_decision==DecisionValue.REJECT
        repo.close()
        repo=ProjectRepository.open(tmp_path/"database"/"projects.db")
        assert repo.get_snapshot(run.run_id).decisions[0].manual_override==DecisionValue.KEEP
    finally:
        repo.close()


def test_undo_redo_survive_process_restart_and_restore_source_auto(tmp_path):
    repo,run,_=_project(tmp_path,("a",))
    repo.store_decision(DecisionRecord(
        run_id=run.run_id,asset_id="a",
        auto_decision=DecisionValue.REJECT,
        issues=frozenset({"DUPLICATE"}),
    ),expected_revision=0)
    service=_service(repo)
    assert service.override(
        run.run_id,"a",DecisionValue.KEEP,expected_revision=1,
    ).keep_count==1
    assert service.undo(run.run_id).reject_count==1
    repo.close()
    repo=ProjectRepository.open(tmp_path/"database"/"projects.db")
    try:
        service=_service(repo)
        restored=service.redo(run.run_id)
        assert restored.keep_count==1
        assert restored.issue_counts=={"DUPLICATE":1}
        assert service.undo(run.run_id).reject_count==1
        assert service.undo(run.run_id) is None
    finally:
        repo.close()


def test_new_review_after_undo_discards_redo_branch(tmp_path):
    repo,run,_=_project(tmp_path,("a",))
    service=_service(repo)
    try:
        service.override(run.run_id,"a",DecisionValue.KEEP,expected_revision=0)
        assert service.undo(run.run_id).pending_count==1
        service.override(run.run_id,"a",DecisionValue.REJECT,expected_revision=2)
        assert service.redo(run.run_id) is None
        assert repo.get_snapshot(run.run_id).reject_count==1
    finally:
        repo.close()


def test_batch_override_atomic_and_one_undo_action(tmp_path):
    repo,run,_=_project(tmp_path,("a","b"))
    service=_service(repo)
    try:
        summary=service.override_many(
            run.run_id,["a","b"],DecisionValue.REJECT,
            expected_revision=0,
        )
        assert summary.revision==1
        assert summary.reject_count==2
        undone=service.undo(run.run_id)
        assert undone.pending_count==2
        assert service.redo(run.run_id).reject_count==2
    finally:
        repo.close()


def test_invalid_batch_rejects_without_partial_write(tmp_path):
    repo,run,_=_project(tmp_path,("a","b"))
    service=_service(repo)
    try:
        with pytest.raises(ValueError,match="ASSET_NOT_IN_RUN"):
            service.override_many(
                run.run_id,["a","unknown"],DecisionValue.REJECT,
                expected_revision=0,
            )
        snapshot=repo.get_snapshot(run.run_id)
        assert snapshot.revision==0
        assert snapshot.pending_count==2
    finally:
        repo.close()


def test_stale_revision_fails_without_overwriting_newer_user_review(tmp_path):
    repo,run,_=_project(tmp_path,("a",))
    service=_service(repo)
    try:
        service.override(run.run_id,"a",DecisionValue.KEEP,expected_revision=0)
        with pytest.raises(StaleRevisionError):
            service.override(run.run_id,"a",DecisionValue.REJECT,expected_revision=0)
        assert repo.get_snapshot(run.run_id).keep_count==1
    finally:
        repo.close()
