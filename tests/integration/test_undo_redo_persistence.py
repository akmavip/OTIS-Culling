"""CM05: persistent review actions remain reversible across process boundaries."""
from otis_culling.domain.contracts import DecisionValue, SourceRoot, SourceRoots
from otis_culling.domain.settings import CullingSettings
from otis_culling.domain.decision_engine import DecisionService
from otis_culling.storage.repository import ProjectRepository


def _setup(tmp_path):
    photos = tmp_path / "source"
    photos.mkdir()
    file = photos / "hello.jpg"
    file.write_bytes(b"untouched original")
    db_path = tmp_path / "store" / "db.sqlite"
    repo = ProjectRepository.open(db_path)
    run = repo.create_run(
        SourceRoots(jpg_root=SourceRoot("root", photos, "JPG")), CullingSettings()
    )
    repo.register_asset(run.run_id, "a", "root", file.name, file)
    return repo, run, file, db_path


def test_restart_undo_redo_and_photo_integrity(tmp_path):
    repo, run, file, db_path = _setup(tmp_path)
    original = file.read_bytes()
    DecisionService(repo).override(run.run_id, "a", DecisionValue.REJECT)
    repo.close()
    repo = ProjectRepository.open(db_path)
    assert DecisionService(repo).undo(run.run_id).pending_count == 1
    repo.close()
    repo = ProjectRepository.open(db_path)
    assert DecisionService(repo).redo(run.run_id).reject_count == 1
    assert repo.get_snapshot(run.run_id).revision == 3
    assert file.read_bytes() == original
    repo.close()


def test_batch_conflict_rolls_back_and_leaves_revision_unchanged(tmp_path):
    repo, run, file, _ = _setup(tmp_path)
    service = DecisionService(repo)
    assert repo.get_snapshot(run.run_id).revision == 0
    try:
        service.override_many(run.run_id, ["a", "missing"], DecisionValue.KEEP)
    except ValueError as exc:
        assert "ASSET_NOT_IN_RUN" in str(exc)
    else:
        assert False, "Expected invalid batch to abort"
    assert repo.get_snapshot(run.run_id).revision == 0
    assert file.read_bytes() == b"untouched original"
    repo.close()
