"""Synthetic validation of the receipt format, with no native process launched."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from PIL import Image
import pytest


CHECKS = (
    "launch_logo", "mode_standard", "mode_cautious", "progress_terminal",
    "results_toggle", "filter_order", "review_queue", "space_pair_focus",
    "keep_pair", "pair_undo_redo_reopen", "history_basename_copy_path",
    "history_relink_forget", "pin_expand", "peer_preview_resize", "copy_modal",
    "copy_album_switch", "bell_persistence", "toast_destination", "copy_failure",
    "copy_cancel", "close_wait_workers",
)
MODELS = {
    "blink": "models/blinkcnn.onnx",
    "clip": "models/clip_vision_uint8.onnx",
    "dino": "models/dinov2_small_uint8.onnx",
    "yunet": "models/face_detection_yunet_2023mar.onnx",
    "hand": "models/hand_landmarker.task",
    "pca": "models/pca_dinov2_32.npz",
    "pose": "models/pose_landmarker_lite.task",
    "parser": "models/selfie_multiclass.onnx",
}


def write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
    return path


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def receipt(tmp_path):
    run = tmp_path / "runs" / "native-100"
    candidate = write(tmp_path / "install" / "OTIS_CULLING.exe", b"synthetic-exe")
    models = {file: digest(write(candidate.parent / file, name.encode())) for name, file in MODELS.items()}
    face_digest = sha256(b"synthetic-face-model").hexdigest()
    subset = tmp_path / "approved-subset-clone"
    photos = {name: digest(write(subset / name, name.encode())) for name in ("a.jpg", "b.jpg")}
    protected = tmp_path / "parent-profile"
    source_profile = write(protected / "state.txt", b"parent")
    protected_digest = sha256(("state.txt\0" + digest(source_profile) + "\n").encode()).hexdigest()
    work_profile = run / "profile"
    work_profile.mkdir(parents=True)
    screenshot = run / "screenshot.png"
    Image.new("RGB", (12, 14), "blue").save(screenshot)
    identity = {"git_head": "a" * 40, "source_digest": "b" * 64, "model_digest": "c" * 64,
                "manifest_digest": "d" * 64}
    owned = [{"pid": pid, "create_time": 100.0 + pid} for pid in (10, 20, 21)]
    wrapper = dict(name=run.name, pid=10, create_time=110.0, status="PASS", **{"pass": True},
                   owned_processes=owned, remaining_owned_pids=[], exit_code=0, diagnostic="",
                   argv=["powershell.exe", "-NoProfile", "-File", "tools/eval/native_v5_smoke.ps1",
                         "-Exe", str(candidate), "-Output", str(run), "-AlbumSubset", str(subset),
                         "-Scale", "1.0"],
                   env_paths={"QT_QPA_PLATFORM": None, "LOCALAPPDATA": str(work_profile / "localappdata"),
                              "APPDATA": str(work_profile / "appdata"), "TEMP": str(run / "temp"),
                              "TMP": str(run / "temp"), "OTIS_QA_PROFILE": str(work_profile)})
    write(run / "child_receipt.json", wrapper)
    write(run / "receipt.json", dict(wrapper, identity=identity, profile=str(work_profile)))
    models_used = [{"name": name, "sha256": models[file], "required": True, "status": "OK",
                    "provider": "CPUExecutionProvider"}
                   for name, file in MODELS.items() if name not in {"clip", "parser"}]
    models_used.append(dict(name="face", sha256=face_digest, required=True, status="OK", provider="CPU"))
    assertions = {name: dict(status="PASS", observed=True, pid=21, method="UIA",
                             screenshot="screenshot.png", screenshot_sha256=digest(screenshot))
                  for name in CHECKS}
    catalog = work_profile / "sessions.db"
    with sqlite3.connect(catalog) as db:
        db.execute("CREATE TABLE session_catalog(run_id TEXT, source_root TEXT, total INTEGER)")
        db.execute("CREATE TABLE run_photo_snapshots(run_id TEXT, asset_id TEXT, payload_json TEXT)")
        db.execute("INSERT INTO session_catalog VALUES(?,?,?)", ("run-A", str(subset), len(photos)))
        for name, image_hash in photos.items():
            asset = name[0]
            payload = dict(primary={"relative": name, "analysis_fingerprint": {"sha256": image_hash}},
                           decision={"override": True}, quality_evidence={"merge_manual_pair_v1": ["a", "b"],
                                                                          "merge_protected": True})
            db.execute("INSERT INTO run_photo_snapshots VALUES(?,?,?)", ("run-A", asset, json.dumps(payload)))
    copy = write(run / "copies" / "a.jpg", (subset / "a.jpg").read_bytes())
    result = dict(schema_version=1, scope="full-acceptance", interactive=True, synthetic=False, status="PASS",
                  scale=1, profile=str(work_profile), exe=str(candidate), exe_sha256=digest(candidate),
                  source_commit="a" * 40, source_before=photos, source_after=photos,
                  bootloader_pid=20, window={"pid": 21, "handle": 36, "visible": True},
                  processes=[dict(row, exe=str(candidate), exit_code=0, parent_pid=parent, forced=False)
                             for row, parent in zip(owned[1:], (10, 20))],
                  close_request={"method": "WM_CLOSE", "renderer_pid": 21}, remaining_owned_pids=[],
                  model_health=models_used, assertions=assertions,
                  catalog={"path": "profile/sessions.db", "sha256": digest(catalog),
                           "run_id": "run-A", "pair_ids": ["a", "b"]},
                  copies={"a.jpg": {"path": "copies/a.jpg", "sha256": digest(copy)}})
    result_path = write(run / "native-result.json", result)
    manifest = dict(schema_version=1, scale=1, identity=identity,
                    candidate={"path": str(candidate), "sha256": digest(candidate), "source_commit": "a" * 40,
                               "face_model_sha256": face_digest, "sidecar_sha256": models},
                    subset={"root": str(subset), "files": photos},
                    protected_profile={"root": str(protected), "tree_sha256": protected_digest},
                    native_result_sha256=digest(result_path))
    return run, manifest, result


def reseal(receipt, result):
    run, manifest, _ = receipt
    manifest["native_result_sha256"] = digest(write(run / "native-result.json", result))


def test_complete_contract_validates_without_writing_protected_profile(receipt):
    from tools.eval.verify_v5_smoke import validate_receipt

    run, manifest, _ = receipt
    protected = Path(manifest["protected_profile"]["root"]) / "state.txt"
    before = protected.read_bytes(), protected.stat().st_mtime_ns
    assert validate_receipt(run, manifest)["status"] == "PASS"
    assert (protected.read_bytes(), protected.stat().st_mtime_ns) == before
    assert not (run / "profile" / "sessions.db-wal").exists()
    assert not (run / "profile" / "sessions.db-shm").exists()


@pytest.mark.parametrize(("key", "value", "match"), [
    ("scope", "startup-only", "full acceptance"),
    ("synthetic", True, "full acceptance"),
    ("interactive", False, "full acceptance"),
    ("exe_sha256", "0" * 64, "EXE"),
    ("source_commit", "0" * 40, "source commit"),
    ("remaining_owned_pids", [21], "process"),
])
def test_rejects_incomplete_or_wrong_result_identity(receipt, key, value, match):
    from tools.eval.verify_v5_smoke import validate_receipt

    run, manifest, result = receipt
    reseal(receipt, dict(result, **{key: value}))
    with pytest.raises(ValueError, match=match):
        validate_receipt(run, manifest)


@pytest.mark.parametrize("failure", ["missing_assertion", "missing_screen", "wrong_pid", "forced",
                                     "missing_runtime_model", "missing_sidecar", "source_changed",
                                     "copy_changed", "profile_changed", "result_changed", "wrapper_timeout"])
def test_fails_closed_when_a_required_proof_is_missing_or_invalid(receipt, failure):
    from tools.eval.verify_v5_smoke import validate_receipt

    run, manifest, result = receipt
    scenario = deepcopy(result)
    if failure == "missing_assertion":
        scenario["assertions"].pop("keep_pair")
    elif failure == "missing_screen":
        (run / "screenshot.png").unlink()
    elif failure == "wrong_pid":
        scenario["window"]["pid"] = 99
    elif failure == "forced":
        scenario["processes"][1]["forced"] = True
    elif failure == "missing_runtime_model":
        scenario["model_health"].pop()
    elif failure == "missing_sidecar":
        (Path(manifest["candidate"]["path"]).parent / MODELS["pca"]).unlink()
    elif failure == "source_changed":
        write(Path(manifest["subset"]["root"]) / "a.jpg", b"changed source")
    elif failure == "copy_changed":
        write(run / "copies" / "a.jpg", b"wrong copy")
    elif failure == "profile_changed":
        write(Path(manifest["protected_profile"]["root"]) / "state.txt", b"changed parent")
    elif failure == "result_changed":
        write(run / "native-result.json", dict(result, scope="startup-only"))
    elif failure == "wrapper_timeout":
        wrapper = json.loads((run / "receipt.json").read_bytes())
        write(run / "receipt.json", dict(wrapper, status="TIMEOUT", exit_code=15))
    if failure != "result_changed":
        reseal(receipt, scenario)
    with pytest.raises(ValueError):
        validate_receipt(run, manifest)
