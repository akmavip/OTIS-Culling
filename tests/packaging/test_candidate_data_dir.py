from otis_culling.app import SessionStore


def test_sessions_live_in_one_unversioned_app_data_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    v3 = SessionStore(workflow_version=3)
    legacy = SessionStore(workflow_version=2)
    assert v3.root == tmp_path / "OTIS_CULLING"
    assert legacy.root == tmp_path / "OTIS_CULLING"
    # Each workflow keeps its own manual-decision mirror inside the shared folder.
    assert v3.path != legacy.path
    explicit = SessionStore(tmp_path / "my-catalog", workflow_version=3)
    assert explicit.root == tmp_path / "my-catalog"
