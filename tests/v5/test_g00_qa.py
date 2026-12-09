"""G0: real subprocess receipts, not simulated success."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("qa_v5", ROOT / "tools/qa_v5.py")
qa = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(qa)


def test_failed_child_cannot_pass(tmp_path):
    receipt = qa.run_child([sys.executable, "-c", "raise SystemExit(3)"],
                           dict(os.environ), tmp_path / "failed", 10)
    assert receipt["exit_code"] == 3 and receipt["status"] == "FAIL"
    assert not receipt["pass"]
    assert json.loads((tmp_path / "failed/receipt.json").read_text()) == receipt


def test_timeout_is_not_success(tmp_path):
    receipt = qa.run_child([sys.executable, "-c",
        "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);time.sleep(60)"],
        dict(os.environ), tmp_path / "timeout", 2, heartbeat_s=.5)
    assert receipt["status"] == "TIMEOUT" and not receipt["pass"]
    assert (tmp_path / "timeout/receipt.json").is_file()
    assert receipt["remaining_owned_pids"] == []
    assert receipt["owned_processes"]


def test_normal_exit(tmp_path):
    result = qa.run_child([sys.executable, "-c", "print('real child')"],
                          dict(os.environ), tmp_path / "ok", 10)
    assert result["status"] == "PASS" and result["exit_code"] == 0
    assert "real child" in (tmp_path / "ok/stdout.log").read_text()


@pytest.mark.skipif(os.name != "nt", reason="Windows sharing violation semantics")
def test_atomic_heartbeat_survives_a_reader_without_delete_sharing(tmp_path, monkeypatch):
    import ctypes
    from ctypes import wintypes

    path = tmp_path / "heartbeat.json"
    qa.atomic_json(path, {"elapsed": 10})
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    open_file.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    reader = open_file(str(path), 0x80000000, 0x00000001 | 0x00000002, None, 3, 0x80, None)
    assert reader not in (None, ctypes.c_void_p(-1).value)
    waited = []

    def reader_finishes(delay):
        waited.append(delay)
        assert path.read_text(encoding="utf-8").strip().endswith("}")
        assert close(reader)

    try:
        monkeypatch.setattr(qa.time, "sleep", reader_finishes)
        qa.atomic_json(path, {"elapsed": 20})
    finally:
        if not waited:
            close(reader)
    assert len(waited) == 1
    assert qa.read_json(path) == {"elapsed": 20}
    assert not path.with_suffix(".json.partial").exists()


def test_inventory_missing_duplicate_skip_and_failed():
    r = {"status": "PASS", "pass": True, "nodeids": ["a", "b"], "results": {"a":"PASS","b":"SKIP"}}
    report = qa.report_suite([r, r], ["a","b","c"])
    assert report["missing"] == ["c"]
    assert report["duplicate"] == ["a","b"]
    assert report["skipped"] == ["b"]
    assert not report["pass"]
    assert not qa.report_suite([], [])["pass"]
    assert not qa.report_suite([dict(r, status="CRASH", pass_=False)], ["a","b"])["pass"]


def test_invalid_or_empty_junit(tmp_path):
    assert not qa.read_junit(tmp_path / "missing.xml")
    p = tmp_path / "bad.xml"
    p.write_text("<invalid")
    assert not qa.read_junit(p)
    p.write_text("<testsuites><testsuite tests='0'/></testsuites>")
    assert not qa.read_junit(p)


@pytest.fixture
def campaign(tmp_path, monkeypatch):
    qa_root = tmp_path / "QA"
    qa_root.mkdir()
    monkeypatch.setattr(qa, "QA_ROOT", qa_root)
    root = qa_root / ("a" * 32)
    root.mkdir()
    (root / "runs").mkdir()
    photo = tmp_path / "one.jpg"
    photo.write_bytes(b"synthetic photo")
    extra = tmp_path / "second.jpg"
    extra.write_bytes(b"synthetic extra")
    data = {"schema": 1, "root": str(root), "repo": str(qa.REPO),
            "album": str(tmp_path), "album_manifest": [qa.file_record(photo, tmp_path)],
            "extra_three_manifest": [qa.file_record(extra, tmp_path)],
            "model_manifest": [], "profile_root": str(root / "runs")}
    data["manifest_digest"] = qa.manifest_digest(data)
    qa.atomic_json(root / "CAMPAIGN.json", data)
    return root, data, photo, extra


def test_path_guards_and_name(campaign, tmp_path):
    root, data, photo, extra = campaign
    with pytest.raises(ValueError):
        qa.prepare_run(root, "../escape")
    run, env, provenance = qa.prepare_run(root, "cold")
    assert run == root / "runs/cold"
    for key in ("LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "OTIS_QA_PROFILE"):
        assert Path(env[key]).resolve().is_relative_to(run)
    assert env["OTIS_CULLING_MODELS"] == str(qa.REPO / "models")
    with pytest.raises(ValueError):
        qa.prepare_run(root, "cold")
    with pytest.raises(ValueError):
        qa.validate_profile_arg(root, run, tmp_path / "outside")
    assert qa.validate_profile_arg(root, run, run / "profile") == run / "profile"
    with pytest.raises(ValueError):
        qa.validate_members(data, [photo, extra, tmp_path / "fourth.jpg"])
    assert len(qa.validate_members(data, [photo, extra])) == 2
    photo.write_bytes(b"modified photo")
    with pytest.raises(ValueError):
        qa.validate_members(data, [photo])


def test_valid_clone_and_stale_parent(campaign):
    root, data, _, _ = campaign
    run, env, provenance = qa.prepare_run(root, "std-cold")
    db = run / "profile/example.db"
    db.write_bytes(b"fresh cache")
    identity = qa.current_identity(data)
    rec = {"name":"std-cold", "status":"PASS","pass":True,"exit_code":0,
           "remaining_owned_pids":[], "identity":identity,
           "profile_digest":qa.tree_digest(run / "profile")}
    qa.atomic_json(run / "receipt.json", rec)
    warm, _, source = qa.prepare_run(root, "warm", reuse="std-cold")
    assert (warm / "profile/example.db").read_bytes() == b"fresh cache"
    (warm / "profile/example.db").write_bytes(b"changed")
    assert qa.tree_digest(run / "profile") == rec["profile_digest"]
    assert source["parent"] == "std-cold"
    rec["identity"] = dict(identity, git_head="stale")
    qa.atomic_json(run / "receipt.json", rec)
    with pytest.raises(ValueError):
        qa.prepare_run(root, "stale", reuse="std-cold")
    rec["identity"] = identity
    rec["status"] = "FAIL"
    qa.atomic_json(run / "receipt.json", rec)
    with pytest.raises(ValueError):
        qa.prepare_run(root, "failed-parent", reuse="std-cold")


def test_cli_refuses_wrong_album_and_existing_output(tmp_path):
    proc = subprocess.run([sys.executable, str(ROOT / "tools/qa_v5.py"), "init",
                           "--output-dir", str(tmp_path), "--album", str(tmp_path)],
                          capture_output=True, text=True)
    assert proc.returncode != 0
    assert not (tmp_path / "CAMPAIGN.json").exists()


def test_real_run_does_not_inherit_model_bypass(campaign, monkeypatch):
    root, *_ = campaign
    monkeypatch.setenv("OTIS_CULLING_MODELS", "fake-model-dir")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k nobody")
    monkeypatch.setenv("OTIS_MODEL_TEST_BYPASS", "1")
    _, env, _ = qa.prepare_run(root, "real")
    assert env["OTIS_CULLING_MODELS"] == str(qa.REPO / "models")
    assert "PYTEST_ADDOPTS" not in env
    assert "OTIS_MODEL_TEST_BYPASS" not in env


def test_child_receipt_is_not_final_acceptance(tmp_path):
    out = tmp_path / "child"
    receipt = qa.run_child([sys.executable, "-c", "print('done')"],
                           dict(os.environ), out, 10, receipt_name="child_receipt.json")
    assert receipt["status"] == "PASS"
    assert (out / "child_receipt.json").is_file()
    assert not (out / "receipt.json").exists()


def test_untrusted_campaign_not_a_production_manifest(campaign):
    root, data, _, _ = campaign
    with pytest.raises(ValueError):
        qa.validate_campaign_membership(data)


def test_cli_guard_avoids_implicit_profile_outside_run(campaign):
    root, *_ = campaign
    run = root / "runs/cold"
    with pytest.raises(ValueError):
        qa.validate_run_args(["tools/eval/run_folder.py", "album", str(run / "result.json")],
                             root, run)
    with pytest.raises(ValueError):
        qa.validate_pytest_args(["-oaddopts=--basetemp=C:/outside", "tests"])
    with pytest.raises(ValueError):
        qa.validate_pytest_args(["--basetemp", "C:/outside", "tests"])


def test_success_exit_with_missing_photo_result_is_incomplete(campaign):
    root, data, *_ = campaign
    run, env, source = qa.prepare_run(root, "missing-result")
    (root / "RUNS.md").write_text("# runs")
    identity = qa.current_identity(data)
    receipt = {"name":run.name, "status":"PASS", "pass":True, "exit_code":0, "diagnostic":""}
    final = qa.finalize_receipt(receipt, run, root, data, identity, source, require_photo_result=True)
    assert final["status"] == "INCOMPLETE" and not final["pass"]
