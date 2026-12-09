"""QA child imports must work independently of cwd while isolation stays intact."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("qa_v5_import_bootstrap", ROOT / "tools/qa_v5.py")
qa = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(qa)


def isolated_campaign(tmp_path, monkeypatch):
    """Construct only test campaign metadata; use the actual environment builder."""
    qa_root = tmp_path / "QA"
    root = qa_root / ("b" * 32)
    (root / "runs").mkdir(parents=True)
    monkeypatch.setattr(qa, "QA_ROOT", qa_root)
    # Empty models are permitted for synthetic unit campaign metadata. No model
    # files or inference are needed to exercise Python's fresh-process imports.
    monkeypatch.setattr(qa, "model_manifest", lambda: [])
    data = {
        "schema": 1, "root": str(root), "repo": str(qa.REPO),
        "album": str(tmp_path), "album_manifest": [], "extra_three_manifest": [],
        "model_manifest": [], "profile_root": str(root / "runs"),
    }
    data["manifest_digest"] = qa.manifest_digest(data)
    qa.atomic_json(root / "CAMPAIGN.json", data)
    return root


def test_prepared_unit_child_imports_source_and_tools_from_unrelated_cwd(tmp_path, monkeypatch):
    campaign = isolated_campaign(tmp_path, monkeypatch)
    unrelated = tmp_path / "unrelated-working-directory"
    unrelated.mkdir()
    ambient = tmp_path / "untrusted-pythonpath"
    ambient.mkdir()
    (ambient / "otis_culling.py").write_text(
        "raise RuntimeError('inherited PYTHONPATH must not be used')\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(ambient))
    monkeypatch.setenv("PYTHONHOME", str(tmp_path / "invalid-python-home"))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setenv("OTIS_CULLING_MODELS", str(tmp_path / "ambient-models"))
    monkeypatch.setenv("OTIS_MODEL_TEST_BYPASS", "1")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--override-ini=pythonpath=.")
    for key in ("APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
        monkeypatch.setenv(key, str(tmp_path / ("ambient-" + key.lower())))

    run, env, provenance = qa.prepare_run(campaign, "import-bootstrap", unit=True)
    assert provenance == {}
    assert not unrelated.is_relative_to(ROOT)
    child = """
import json
import os
from pathlib import Path
import sys
import otis_culling
import tools.qa_v5 as imported_qa

keys = ("APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "OTIS_QA_PROFILE",
        "OTIS_CULLING_MODELS", "QT_QPA_PLATFORM", "PYTHONHOME",
        "OTIS_MODEL_TEST_BYPASS", "PYTEST_ADDOPTS")
print(json.dumps({
    "package_file": str(Path(otis_culling.__file__).resolve()),
    "tool_file": str(Path(imported_qa.__file__).resolve()),
    "cwd": str(Path.cwd().resolve()),
    "safe_path": sys.flags.safe_path,
    "pythonpath": os.environ.get("PYTHONPATH", "").split(os.pathsep),
    "sys_path": sys.path,
    "environment": {key: os.environ.get(key) for key in keys},
    "model_entries": [path.name for path in Path(os.environ["OTIS_CULLING_MODELS"]).iterdir()],
}))
"""
    # -P removes the implicit cwd/script-directory import path. Both repository
    # packages therefore must be provided by prepare_run's explicit environment.
    completed = subprocess.run(
        [sys.executable, "-P", "-c", child], cwd=unrelated, env=env,
        capture_output=True, text=True, encoding="utf-8", timeout=20, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    observed = json.loads(completed.stdout)
    assert Path(observed["package_file"]) == (ROOT / "src/otis_culling/__init__.py").resolve()
    assert Path(observed["tool_file"]) == (ROOT / "tools/qa_v5.py").resolve()
    assert Path(observed["cwd"]) == unrelated.resolve()
    assert observed["safe_path"] is True

    expected_import_paths = [(ROOT / "src").resolve(), ROOT.resolve()]
    assert [Path(value).resolve() for value in observed["pythonpath"]] == expected_import_paths
    search_paths = [Path(value).resolve() for value in observed["sys_path"] if value]
    assert search_paths.index(expected_import_paths[0]) < search_paths.index(expected_import_paths[1])
    assert ambient.resolve() not in search_paths

    child_env = observed["environment"]
    expected_storage = {
        "APPDATA": run / "profile/appdata",
        "LOCALAPPDATA": run / "profile/localappdata",
        "TEMP": run / "temp",
        "TMP": run / "temp",
        "OTIS_QA_PROFILE": run / "profile",
        "OTIS_CULLING_MODELS": run / "empty-models",
    }
    for key, expected in expected_storage.items():
        assert Path(child_env[key]).resolve() == expected.resolve()
        assert Path(child_env[key]).resolve().is_relative_to(run.resolve())
    assert observed["model_entries"] == []
    assert child_env["QT_QPA_PLATFORM"] == "offscreen"
    for forbidden in ("PYTHONHOME", "OTIS_MODEL_TEST_BYPASS", "PYTEST_ADDOPTS"):
        assert child_env[forbidden] is None


@pytest.mark.parametrize("override", ["--override-ini=pythonpath=.", "-opythonpath=."])
def test_pytest_import_override_remains_rejected(override):
    target = "tests/v5/test_g00_qa_import_bootstrap.py"
    assert qa.validate_pytest_args([target]) == [target]
    with pytest.raises(ValueError, match="may not override QA isolation or receipt paths"):
        qa.validate_pytest_args([override, target])
