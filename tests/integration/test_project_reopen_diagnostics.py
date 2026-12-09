"""CM13: project history/relink safety and no source deletion by forget."""
from otis_culling.domain.contracts import SourceRoot, SourceRoots
from otis_culling.domain.settings import CullingSettings
from otis_culling.storage.repository import ProjectRepository
from otis_culling.desktop.history_page import ProjectService


def test_project_history_and_forget_never_mutate_photo_source(tmp_path):
    root=tmp_path/"source"
    root.mkdir()
    image=root/"portrait.jpg"
    image.write_bytes(b"original untouched")
    repo=ProjectRepository.open(tmp_path/"app"/"db.sqlite")
    run=repo.create_run(SourceRoots(jpg_root=SourceRoot("a",root,"JPG")),CullingSettings())
    repo.register_asset(run.run_id,"photo","a",image.name,image)
    service=ProjectService(repo)
    assert run.run_id in service.list_runs()
    assert service.forget_project(run.project_id)
    assert service.list_runs()==[]
    assert image.read_bytes()==b"original untouched"
    repo.close()


def test_missing_volume_reports_relink_required_without_deleting_db(tmp_path):
    root=tmp_path/"source"
    root.mkdir()
    repo=ProjectRepository.open(tmp_path/"app"/"db.sqlite")
    run=repo.create_run(SourceRoots(jpg_root=SourceRoot("a",root,"JPG")),CullingSettings())
    root.rename(tmp_path/"disconnected")
    service=ProjectService(repo)
    assert "SOURCE_ROOT_MISSING" in service.inspect_run(run.run_id)
    assert run.run_id in service.list_runs()
    repo.close()
