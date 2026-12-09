"""Verify one full Windows V5 native smoke run from a pinned manifest.

The manifest is supplied by QA independently of the runner. It pins
schema_version, scale, the wrapper identity, native_result_sha256, and three
input groups: candidate {path, sha256, source_commit, face_model_sha256,
sidecar_sha256}, subset {root, files}, protected_profile {root, tree_sha256}.
The file maps use relative names. The protected profile tree digest hashes
sorted UTF-8 "relative name NUL file sha256 LF" rows.

The run contains receipt.json, child_receipt.json, native-result.json, the
profile, screenshot files and COPY output. The native result binds process
IDs and creation times to the wrapper, records an observed UIA screenshot per
check, and identifies closed SQLite and copied files for read-only validation.
A successful diagnostic or a passed synthetic test cannot satisfy a native run.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from contextlib import closing
from hashlib import file_digest, sha256
import json
from math import isfinite
from pathlib import Path
import re
import sqlite3

from PIL import Image


REQUIRED_ASSERTIONS = (
    "launch_logo", "mode_standard", "mode_cautious", "progress_terminal",
    "results_toggle", "filter_order", "review_queue", "space_pair_focus",
    "keep_pair", "pair_undo_redo_reopen", "history_basename_copy_path",
    "history_relink_forget", "pin_expand", "peer_preview_resize", "copy_modal",
    "copy_album_switch", "bell_persistence", "toast_destination", "copy_failure",
    "copy_cancel", "close_wait_workers",
)
MODEL_FILES = {
    "blink": "models/blinkcnn.onnx",
    "clip": "models/clip_vision_uint8.onnx",
    "dino": "models/dinov2_small_uint8.onnx",
    "yunet": "models/face_detection_yunet_2023mar.onnx",
    "hand": "models/hand_landmarker.task",
    "pca": "models/pca_dinov2_32.npz",
    "pose": "models/pose_landmarker_lite.task",
    "parser": "models/selfie_multiclass.onnx",
}
OPTIONAL_MODELS = {"clip", "parser"}


def _require(valid, error):
    if not valid:
        raise ValueError(error)


def _hex(value, length=64):
    return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{length}}}", value) is not None


def _reparse(path):
    return path.is_symlink() or path.is_junction()


def _file(root, name):
    path = Path(name)
    _require(not path.anchor and path.parts and ".." not in path.parts, f"invalid receipt path: {name}")
    for piece in path.parts:
        root = root / piece
        _require(not _reparse(root), f"reparse path is not evidence: {name}")
    _require(root.is_file(), f"required evidence file missing: {name}")
    return root


def _hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _load(path):
    return json.loads(path.read_bytes())


def _same_path(first, second):
    return Path(first).resolve() == Path(second).resolve()


def _tree_digest(root):
    _require(root.is_dir() and not _reparse(root), "protected profile is not an ordinary directory")
    rows = []
    for folder, dirs, files in root.walk():
        _require(not any(_reparse(folder / name) for name in dirs), "reparse path in protected profile")
        for name in files:
            path = folder / name
            _require(path.is_file() and not _reparse(path), "invalid protected profile file")
            rows.append((path.relative_to(root).as_posix(), _hash(path)))
    tree = sha256()
    for name, digest in sorted(rows):
        tree.update(f"{name}\0{digest}\n".encode())
    return tree.hexdigest()


def _clean_exit(receipt):
    return (receipt.get("status") == "PASS" and receipt.get("pass") is True
            and type(receipt.get("exit_code")) is int and receipt["exit_code"] == 0
            and receipt.get("remaining_owned_pids") == [] and receipt.get("diagnostic") == "")


def _arg(argv, label):
    matches = [index for index, arg in enumerate(argv) if arg.casefold() == label.casefold()]
    _require(len(matches) == 1 and matches[0] + 1 < len(argv), f"missing or repeated {label}")
    return argv[matches[0] + 1]


def _wrapper(run, manifest, candidate, subset):
    wrapper = _load(_file(run, "receipt.json"))
    child = _load(_file(run, "child_receipt.json"))
    _require(_clean_exit(wrapper) and _clean_exit(child), "wrapper process did not exit naturally")
    fields = ("name", "pid", "create_time", "argv", "owned_processes", "env_paths")
    _require(all(child[key] == wrapper[key] for key in fields) and wrapper["name"] == run.name,
             "wrapper and child process receipts disagree")
    identity = manifest["identity"]
    _require(wrapper["identity"] == identity and _hex(identity["git_head"], 40)
             and all(_hex(identity[key]) for key in ("source_digest", "manifest_digest", "model_digest")),
             "wrong source or model identity in wrapper receipt")
    argv = wrapper["argv"]
    script = _arg(argv, "-File").replace("\\", "/").casefold()
    _require(script == "tools/eval/native_v5_smoke.ps1" or script.endswith("/tools/eval/native_v5_smoke.ps1"),
             "wrapper did not run the native smoke collector")
    _require(_same_path(_arg(argv, "-Exe"), candidate)
             and _same_path(_arg(argv, "-AlbumSubset"), subset)
             and _same_path(_arg(argv, "-Output"), run)
             and float(_arg(argv, "-Scale")) == manifest["scale"],
             "wrapper invocation does not match the candidate, subset, output or scale")
    env = wrapper["env_paths"]
    profile = run / "profile"
    _require(not env["QT_QPA_PLATFORM"] and _same_path(wrapper["profile"], profile),
             "wrapper did not use the interactive QA profile")
    expected_env = {"OTIS_QA_PROFILE": profile, "LOCALAPPDATA": profile / "localappdata",
                    "APPDATA": profile / "appdata", "TEMP": run / "temp", "TMP": run / "temp"}
    _require(all(_same_path(env[name], path) for name, path in expected_env.items()),
             "wrapper profile or temporary directories are not isolated")
    return wrapper


def _verify_models(candidate, result, manifest):
    sidecars = manifest["sidecar_sha256"]
    _require(set(sidecars) == set(MODEL_FILES.values()), "incomplete packaged sidecar model manifest")
    for path, expected in sidecars.items():
        _require(_hex(expected) and _hash(_file(candidate.parent, path)) == expected,
                 f"packaged model digest differs: {path}")
    face = manifest["face_model_sha256"]
    _require(_hex(face), "missing bundled face model identity")
    expected = {"face": face, **{name: sidecars[path] for name, path in MODEL_FILES.items()}}
    measures = result["model_health"]
    names = [row["name"] for row in measures]
    required = set(expected) - OPTIONAL_MODELS
    _require(len(names) == len(set(names)) and required <= set(names) <= expected.keys(),
             "required model health evidence is missing or duplicated")
    for row in measures:
        name = row["name"]
        _require(row["sha256"] == expected[name] and row["required"] is (name in required),
                 f"wrong runtime model identity: {name}")
        if name in required:
            _require(row["status"] == "OK" and isinstance(row["provider"], str) and row["provider"].strip(),
                     f"required model did not load and run: {name}")


def _owned_processes(wrapper, result, candidate):
    entries = wrapper["owned_processes"]
    owned = {item["pid"]: item["create_time"] for item in entries}
    _require(len(owned) == len(entries) and owned.get(wrapper["pid"]) == wrapper["create_time"],
             "invalid wrapper process inventory")
    _require(result["remaining_owned_pids"] == [], "native process still running")
    boot = result["bootloader_pid"]
    window = result["window"]
    renderer = window["pid"]
    _require(type(window["handle"]) is int and window["handle"] > 0 and window["visible"] is True,
             "native window was not visible")
    close = result["close_request"]
    _require(close["method"] == "WM_CLOSE" and close["renderer_pid"] == renderer,
             "native process did not receive normal window close")
    entries = result["processes"]
    processes = {row["pid"]: row for row in entries}
    _require(len(processes) == len(entries) and boot != renderer and {boot, renderer} <= processes.keys()
             and processes[renderer]["parent_pid"] == boot,
             "native window PID is not owned by the recorded candidate")
    for pid, row in processes.items():
        _require(type(pid) is int and pid > 0 and pid != wrapper["pid"] and pid in owned
                 and isfinite(row["create_time"]) and abs(row["create_time"] - owned[pid]) <= .002
                 and row["parent_pid"] in owned and row["parent_pid"] != pid
                 and _same_path(row["exe"], candidate) and row["forced"] is False
                 and type(row["exit_code"]) is int and row["exit_code"] == 0,
                 f"candidate process identity or real exit invalid: PID {pid}")
    return renderer


def _assertions(run, assertions, renderer):
    checked = {}
    for name in REQUIRED_ASSERTIONS:
        item = assertions.get(name, {})
        _require(item.get("status") == "PASS" and item.get("observed") is True
                 and item.get("method") == "UIA" and item.get("pid") == renderer,
                 f"required native assertion was not observed: {name}")
        screenshot = _file(run, item["screenshot"])
        if screenshot not in checked:
            with Image.open(screenshot) as image:
                _require(image.format == "PNG", f"native screenshot is not PNG: {name}")
                image.verify()
            checked[screenshot] = _hash(screenshot)
        _require(checked[screenshot] == item["screenshot_sha256"], f"wrong screenshot digest: {name}")


def _verify_catalog(run, catalog, source, photos):
    file = _file(run, catalog["path"])
    _require(file.is_relative_to(run / "profile"), "catalog is outside the isolated profile")
    _require(_hash(file) == catalog["sha256"], "catalog digest differs")
    _require(not any(file.with_name(file.name + suffix).exists() for suffix in ("-wal", "-journal")),
             "catalog is not a closed SQLite snapshot")
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        run_id = catalog["run_id"]
        entry = db.execute("SELECT source_root,total FROM session_catalog WHERE run_id=?", (run_id,)).fetchone()
        _require(entry is not None and _same_path(entry[0], source) and entry[1] == len(photos),
                 "catalog run does not cover the approved subset")
        records = db.execute("SELECT asset_id,payload_json FROM run_photo_snapshots WHERE run_id=?", (run_id,))
        seen = {}
        pair = sorted(catalog["pair_ids"])
        _require(len(pair) == 2 and pair[0] != pair[1], "catalog pair IDs are not distinct")
        pinned = set()
        for asset_id, payload in records:
            record = json.loads(payload)
            member = record["primary"]
            relative = Path(member["relative"]).as_posix()
            _require(relative not in seen, "duplicate source in catalog")
            seen[relative] = member["analysis_fingerprint"]["sha256"]
            quality = record["quality_evidence"]
            if quality.get("merge_manual_pair_v1") == pair:
                _require(quality.get("merge_protected") is True and record["decision"]["override"] is True,
                         "catalog has an unprotected or non-manual pair member")
                pinned.add(asset_id)
        _require(seen == photos and pinned == set(pair), "catalog source or exact pair mismatch")


def _verify_sources_and_copies(run, source, photos, result):
    _require(len(photos) >= 2 and result["source_before"] == photos == result["source_after"],
             "input subset receipt differs from the approved manifest")
    for relative, expected in photos.items():
        _require(_hex(expected) and _hash(_file(source, relative)) == expected,
                 f"source photo changed: {relative}")
    copies = result["copies"]
    _require(isinstance(copies, Mapping) and copies and copies.keys() <= photos.keys(),
             "COPY output does not identify approved source photos")
    paths = set()
    for name, copy in copies.items():
        path = _file(run, copy["path"])
        _require(path.is_relative_to(run / "copies") and path not in paths
                 and _hash(path) == copy["sha256"] == photos[name],
                 f"COPY digest or destination differs: {name}")
        paths.add(path)


def validate_receipt(run: Path, manifest: Mapping) -> dict:
    """Return per-scale PASS only after validating all independent evidence."""
    try:
        _require(run.is_dir() and not _reparse(run), "receipt directory is not isolated")
        run = run.resolve()
        scale = manifest["scale"]
        _require(manifest["schema_version"] == 1 and type(scale) in (int, float) and scale in (1, 1.25),
                 "invalid native receipt schema or scale")
        pinned = manifest["candidate"]
        candidate = Path(pinned["path"])
        _require(candidate.is_absolute() and candidate.suffix.casefold() == ".exe"
                 and _hex(pinned["sha256"]) and _hash(_file(candidate.parent, candidate.name)) == pinned["sha256"],
                 "native EXE digest does not match the verified build")
        source = Path(manifest["subset"]["root"])
        protected = Path(manifest["protected_profile"]["root"])
        _require(source.is_absolute() and source.is_dir() and not _reparse(source)
                 and protected.is_absolute(), "source or protected profile is not an ordinary absolute directory")
        source, protected = source.resolve(), protected.resolve()
        _require(not any(first.is_relative_to(second) for first, second in
                         ((run, source), (source, run), (run, protected), (protected, run),
                          (source, protected), (protected, source))),
                 "QA output, source subset and protected profile must be separate")
        wrapper = _wrapper(run, manifest, candidate, source)
        evidence = _file(run, "native-result.json")
        _require(_hash(evidence) == manifest["native_result_sha256"], "native result digest differs")
        result = _load(evidence)
        _require(result["schema_version"] == 1 and result["scope"] == "full-acceptance"
                 and result["status"] == "PASS" and result["interactive"] is True and result["synthetic"] is False,
                 "native result is not a full acceptance run")
        _require(result["scale"] == scale and _same_path(result["profile"], run / "profile"),
                 "native result profile or scale mismatch")
        _require(_same_path(result["exe"], candidate) and result["exe_sha256"] == pinned["sha256"],
                 "native result used a different EXE")
        _require(_hex(pinned["source_commit"], 40) and result["source_commit"] == pinned["source_commit"],
                 "native source commit mismatch")
        renderer = _owned_processes(wrapper, result, candidate)
        _verify_models(candidate, result, pinned)
        _assertions(run, result["assertions"], renderer)
        photos = manifest["subset"]["files"]
        _verify_sources_and_copies(run, source, photos, result)
        _verify_catalog(run, result["catalog"], source, photos)
        _require(_tree_digest(protected) == manifest["protected_profile"]["tree_sha256"],
                 "protected source profile changed")
        return {"status": "PASS", "scale": scale, "candidate_sha256": pinned["sha256"],
                "source_commit": pinned["source_commit"], "renderer_pid": renderer}
    except (OSError, TypeError, KeyError, AttributeError, sqlite3.Error) as exc:
        raise ValueError(f"invalid or incomplete native receipt: {exc}") from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        validated = validate_receipt(args.receipt, _load(args.manifest))
    except (ValueError, OSError) as exc:
        print(f"Native receipt rejected: {exc}")
        return 1
    print(json.dumps(validated, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
