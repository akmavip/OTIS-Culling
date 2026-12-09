"""Check the data layout the Windows one-file build passes to PyInstaller."""
from pathlib import Path
import runpy
import shutil

import pytest
from otis_culling.storage import repository


def test_spec_bundles_schema_where_project_repository_reads_it(tmp_path, monkeypatch):
    hooks = pytest.importorskip("PyInstaller.utils.hooks")
    pytest.importorskip("PyInstaller.utils.win32.versioninfo")
    for name in ("collect_dynamic_libs", "copy_metadata"):
        monkeypatch.setattr(hooks, name, lambda *args, **kwargs: [])
    monkeypatch.setattr(hooks, "collect_all", lambda *args, **kwargs: ([], [], []))
    root = Path(__file__).resolve().parents[2]
    captured = []

    class CapturedAnalysis(Exception):
        pass

    def capture_analysis(*args, datas, **kwargs):
        captured.extend(datas)
        raise CapturedAnalysis

    with pytest.raises(CapturedAnalysis):
        runpy.run_path(str(root / "OTIS_CULLING.spec"),
                       init_globals={"SPECPATH": str(root), "Analysis": capture_analysis})
    for source, directory in captured:
        if Path(source).suffix == ".sql":
            destination = tmp_path / directory / Path(source).name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
    monkeypatch.setattr(repository, "__file__", str(tmp_path / "otis_culling" / "storage" / "repository.py"))
    repo = repository.ProjectRepository.open(tmp_path / "new.sqlite")
    try:
        assert repo.connection.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        repo.close()
