"""CM10 settings revisions are durable and reject stale concurrent edits."""
import pytest

from otis_culling.domain.contracts import SourceRoot, SourceRoots
from otis_culling.domain.settings import CullingSettings
from otis_culling.storage.repository import ProjectRepository,StaleRevisionError
from otis_culling.workflows.settings_controller import SettingsController


def test_save_reload_and_stale_settings_revision(tmp_path):
    root=tmp_path/"photos"
    root.mkdir()
    path=tmp_path/"cache"/"projects.db"
    repo=ProjectRepository.open(path)
    run=repo.create_run(
        SourceRoots(jpg_root=SourceRoot("r",root,"JPG")),CullingSettings()
    )
    first=SettingsController(repository=repo,run_id=run.run_id)
    second=SettingsController(repository=repo,run_id=run.run_id)
    first.open_draft()
    second.open_draft()
    first.set_draft("blur_sensitivity",15)
    assert first.commit().blur_sensitivity==15
    second.set_draft("blur_sensitivity",90)
    with pytest.raises(StaleRevisionError):
        second.commit()
    repo.close()
    reopened=ProjectRepository.open(path)
    assert SettingsController(repository=reopened,run_id=run.run_id).active.blur_sensitivity==15
    reopened.close()
