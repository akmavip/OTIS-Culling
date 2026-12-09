"""Task 5.4 profile provenance and actual fresh-process viewport contracts."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from PIL import Image
import pytest


@pytest.fixture
def request_inputs(tmp_path, monkeypatch):
    from tools import qa_v5 as qa

    campaign = tmp_path / ("d" * 32)
    parent = campaign / "runs" / "std-cold"
    profile = parent / "profile"
    profile.mkdir(parents=True)
    source = tmp_path / "synthetic-album"
    source.mkdir()
    image = source / "one.jpg"
    Image.new("RGB", (64, 48), (90, 120, 150)).save(image)
    (profile / "snapshot.fixture").write_bytes(b"synthetic profile digest")
    photo = qa.file_record(image, source)
    data = {"root": str(campaign), "album": str(source), "album_manifest": [photo],
            "extra_three_manifest": [], "model_manifest": [], "manifest_digest": "test-campaign"}
    identity = {"git_head": "current", "model_digest": qa.json_digest([]), "source_digest": "test-source"}
    monkeypatch.setattr(qa, "QA_ROOT", tmp_path)
    monkeypatch.setattr(qa, "load_campaign", lambda path: data)
    monkeypatch.setattr(qa, "validate_campaign_membership", lambda passed: None)
    monkeypatch.setattr(qa, "current_identity", lambda passed: identity)
    result_path = parent / "result.json"
    result = {"schema_version": 1, "completion_status": "COMPLETE", "clean_close": True,
              "catalog_run_id": "verified-id", "folder": str(source), "count": 1, "mode": "standard",
              "run_kind": "cold", "identity": identity, "membership_digest": qa.json_digest([(image.name, photo)]),
              "rows": [{"file": image.name}]}
    qa.atomic_json(result_path, result)
    receipt = {"name": "std-cold", "status": "PASS", "pass": True, "exit_code": 0, "remaining_owned_pids": [],
               "identity": identity, "profile_digest": qa.tree_digest(profile), "result_sha256": qa.digest(result_path),
               "catalog_run_id": result["catalog_run_id"], "result_status": "COMPLETE",
               "argv": [sys.executable, str(qa.REPO / "tools/eval/run_folder.py"), str(source), str(result_path)]}
    qa.atomic_json(parent / "receipt.json", receipt)
    run, env, _ = qa.prepare_run(campaign, "reopen", reuse="std-cold")
    argv = ["--campaign", str(campaign), "--profile", str(run / "profile")]
    return qa, parent, run, env, argv, result, receipt


def test_accepts_verified_cold_clone_without_reading_album_photo_bytes(request_inputs, monkeypatch):
    from tools.eval import reopen_time

    qa, parent, run, env, argv, _result, _receipt = request_inputs
    original = Path.open

    def guard(path, *args, **kwargs):
        if path.suffix == ".jpg":
            pytest.fail("parent verification read album photo bytes")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    request = reopen_time.parse_args(argv, env=env)
    assert request.run_id == "verified-id"
    assert request.profile == run / "profile"
    assert request.output == run / "reopen-time.json"
    assert request.expected_count == 1
    assert request.full_album is False
    assert qa.tree_digest(request.profile) == qa.tree_digest(parent / "profile")


@pytest.mark.parametrize("change", ["profile", "parent_result", "cautious", "warm", "wrong_env", "outside_profile"])
def test_rejects_wrong_parent_or_altered_clone(request_inputs, change):
    from tools.eval import reopen_time

    qa, parent, run, env, argv, result, receipt = request_inputs
    if change == "profile":
        (run / "profile/snapshot.fixture").write_bytes(b"changed")
    if change == "parent_result":
        qa.atomic_json(parent / "result.json", dict(result, catalog_run_id="unexpected"))
    if change in {"cautious", "warm"}:
        result["mode" if change == "cautious" else "run_kind"] = change
        qa.atomic_json(parent / "result.json", result)
        receipt["result_sha256"] = qa.digest(parent / "result.json")
        qa.atomic_json(parent / "receipt.json", receipt)
        env["OTIS_QA_PARENT_RECEIPT_SHA256"] = qa.digest(parent / "receipt.json")
    if change == "wrong_env":
        env["LOCALAPPDATA"] = str(parent / "profile/localappdata")
    if change == "outside_profile":
        argv[-1] = str(parent / "profile")
    with pytest.raises(ValueError):
        reopen_time.parse_args(argv, env=env)


@pytest.mark.parametrize("stale", [False, True])
def test_measures_paint_and_click_in_a_fresh_process_and_closes(tmp_path, stale):
    from tools import qa_v5 as qa
    from otis_culling.core import CullingSettings, PhotoAsset, PhotoDecision
    from otis_culling.engine import PhotoAnalysis
    from otis_culling.sources.fingerprints import capture_source_fingerprints
    from otis_culling.storage.session_catalog import SessionCatalog

    parent = tmp_path / "parent"
    parent.mkdir()
    source = tmp_path / "synthetic-album"
    source.mkdir()
    rows = []
    for index in range(3):
        image = source / f"{index}.jpg"
        Image.new("RGB", (120, 90), (100 + index, 140, 180)).save(image)
        asset = PhotoAsset(str(index), image, source, image.name, width=120, height=90)
        row = PhotoAnalysis(asset, PhotoDecision(asset.asset_id), status="OK", workflow_version=3)
        row.source_fingerprints = capture_source_fingerprints((image,))
        rows.append(row)
    catalog = SessionCatalog(parent / "sessions-v3.db")
    try:
        entry = catalog.record_run(source, None, source_mode="JPG_PLUS_RAW", records=rows,
                                   settings=CullingSettings(workflow_version=3))
    finally:
        catalog.close()
    parent_hash = qa.tree_digest(parent)
    profile = tmp_path / "cloned-profile"
    shutil.copytree(parent, profile)
    if stale:
        Image.new("RGB", (120, 90), (10, 30, 50)).save(rows[0].asset.path)
    source_hash = {row.asset.path: qa.digest(row.asset.path) for row in rows}
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=str(qa.REPO / "src"), LOCALAPPDATA=str(tmp_path / "local"),
               APPDATA=str(tmp_path / "roam"), USERPROFILE=str(tmp_path))
    child = subprocess.run([
        sys.executable, "-c", '''
import json
from pathlib import Path
import sys
from tools.eval.reopen_time import measure
report = measure(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), 3, timeout_ms=8000)
print(json.dumps(report))
raise SystemExit(0 if report["completion_status"] == "COMPLETE" else 1)
''', str(profile), entry.run_id, str(source),
    ], cwd=qa.REPO, env=env, text=True, capture_output=True, timeout=25)
    assert child.returncode == int(stale), child.stderr + child.stdout
    evidence = json.loads(child.stdout.splitlines()[-1])
    assert evidence["clean_close"] is True
    assert evidence["analysis_started"] is False
    if stale:
        assert evidence["completion_status"] != "COMPLETE"
        assert not evidence["selection_verified"]
    else:
        assert evidence["completion_status"] == "COMPLETE"
        assert evidence["ready_generation"] == evidence["requested_generation"]
        assert evidence["visible_card_count"] == 3
        assert evidence["painted_card_count"] == 3
        assert evidence["selection_verified"]
        assert evidence["usable_seconds"] >= evidence["viewport_ready_seconds"] > 0
    assert parent_hash == qa.tree_digest(parent)
    assert source_hash == {path: qa.digest(path) for path in source_hash}
