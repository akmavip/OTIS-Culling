"""Replay the archived CM14 post-split scenario through the current mini GUI."""
import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


REPO = Path(__file__).resolve().parents[1]
REPLAY = "CM14_CURRENT_REPLAY.json"
COMPARISON = "CM14_CURRENT_COMPARISON.json"
MANIFEST_SHA = "667a2e8b17f6680a45a2a611242374da3d7dbee804645436a8008a1ef0896d59"


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def source_files():
    return {p.relative_to(REPO).as_posix(): sha(p) for p in sorted((REPO / "src").rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo")}


def verify_inputs(root, expected, times):
    files = {p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_file()}
    actual = {name: {"bytes": p.stat().st_size, "sha256": sha(p)} for name, p in files.items()}
    check(actual == expected, "Fixture contents differ from archived path, size or SHA-256")
    check({name: p.stat().st_mtime_ns for name, p in files.items()} == times,
          "Fixture modification times differ from the archive")


def run_ui(snapshot, settings, private):
    os.environ.update(QT_QPA_PLATFORM="offscreen", LOCALAPPDATA=str(private), APPDATA=str(private))
    for key in ("OTIS_CULLING_FACE_LANDMARKER", "OTIS_CULLING_BLINKCNN", "OTIS_CULLING_ENABLE_FACE_RESEARCH"):
        os.environ.pop(key, None)
    import PySide6
    from PySide6.QtCore import qVersion
    from PySide6.QtWidgets import QApplication
    import otis_culling
    from otis_culling.app import MainWindow
    from otis_culling.core import record_outcome, needs_review
    from otis_culling.desktop.issue_presentation import issue_badges
    from otis_culling.face import PITCH_HEAD_DOWN, default_model_paths
    from otis_culling.models.bundled import bundled_face_model

    check(Path(otis_culling.__file__).resolve().is_relative_to(REPO / "src"),
          "The imported application is outside this checkout; set PYTHONPATH to src")
    model = bundled_face_model()
    check(model and default_model_paths() == (model, None), "Verified official bundle unavailable")
    model_sha = sha(model)
    qt = QApplication([])
    window = MainWindow(data_dir=private / "app-state")
    window.show()
    def wait(predicate):
        deadline = time.monotonic() + 180
        while not predicate():
            qt.processEvents()
            if window.last_error:
                raise RuntimeError(window.last_error)
            if time.monotonic() > deadline:
                raise TimeoutError("Timed out waiting for the GUI workflow")
            time.sleep(0.01)
    try:
        opts = window.settings
        opts.blur_sensitivity = settings["blur_level"]
        opts.eye_sensitivity = settings["eye_level"]
        opts.duplicate_sensitivity = settings["duplicate_level"]
        opts.keep_policy = settings["keep_mode"].upper()
        opts.keep_percent = settings["keep_percent"]
        opts.dark_warning_enabled = settings["dark_warning"]
        opts.tilt_enabled = settings["tilt_enabled"]
        opts.intentional_tilt_deg = settings["intentional_tilt_degrees"]
        opts.output_keep_template = settings["transfer_folder_template"]
        check((PITCH_HEAD_DOWN, opts.source_mode, settings["mode"]) ==
              (settings["head_down_degrees"], "JPG_PLUS_RAW", "JPG + RAW"), "Source/pose settings differ")
        window.set_source_folder(snapshot)
        wait(lambda: window.preview_complete and not window._preview_worker.isRunning())
        preview_count = window.model.rowCount()
        window.start_analysis()
        wait(lambda: window.analysis_finished and not window._analysis_worker.isRunning())
        results = {}
        for item in window.model.analyses:
            rel = item.asset.path.relative_to(snapshot).as_posix()
            check(rel not in results, "Repeated result path: " + rel)
            outcome = record_outcome(item)
            face = item.face_evidence
            if item.status == "OK":
                check((face.get("model_provider"), face.get("model_sha256"), face.get("review_only"))
                      == ("CPU", model_sha, True), "Missing observed review-only inference: " + rel)
            results[rel] = {
                "status": item.status,
                "decision": {True: "KEEP", False: "REJECT", None: "REVIEW" if needs_review(item) else "UNCLASSIFIED"}[outcome],
                "auto_keep_flag": item.decision.auto_keep,
                "issues": sorted(item.decision.issues),
                "badge_labels": [b.label for b in issue_badges(item.decision.issues)],
                "duplicate_group": item.decision.group_id, "machine_rank": item.decision.machine_rank,
                "reason_codes": item.decision.reason_codes, "eye_status": item.eye_status,
                "face_count": item.face_count,
                "face_worker": {key: face.get(key) for key in (
                    "model_provider", "model_sha256", "preprocess_version", "review_only", "worker_pid")},
            }
        check(any(r["status"] == "OK" for r in results.values()), "No decoded model observations")
        return {
            "platform": qt.platformName(), "qt_version": qVersion(), "pyside_version": PySide6.__version__,
            "logical_dpi": qt.primaryScreen().logicalDotsPerInch(), "device_pixel_ratio": qt.devicePixelRatio(),
            "model": {"path": model.relative_to(REPO).as_posix(), "sha256": model_sha,
                      "manifest": read(model.with_name(model.name + ".manifest.json"))},
            "effective_settings": asdict(window._analysis_worker.settings),
            "head_down_threshold_degrees": PITCH_HEAD_DOWN, "preview_rows": preview_count,
            "per_photo_results": dict(sorted(results.items())),
        }
    finally:
        window.close()
        wait(lambda: not window.isVisible())
        qt.processEvents()


def group_sets(rows):
    groups = defaultdict(list)
    for path, row in rows.items():
        if row["duplicate_group"] is not None:
            groups[row["duplicate_group"]].append(path)
    return sorted(sorted(paths) for paths in groups.values())


def compare(original, mini):
    old_groups, new_groups = group_sets(original), group_sets(mini)
    old_members = {path: group for group in old_groups for path in group}
    new_members = {path: group for group in new_groups for path in group}
    counts = Counter()
    per_photo = {}
    for path in sorted(set(original) | set(mini)):
        old, new = original.get(path), mini.get(path)
        differences = []
        if old is None or new is None:
            differences.append("mini_only" if old is None else "original_only")
        else:
            if old["decision"] != new["decision"]:
                differences.append("decision")
            if old["machine_rank"] != new["machine_rank"]:
                differences.append("machine_rank")
            if old_members.get(path) != new_members.get(path):
                differences.append("group_membership")
            if sorted(old["displayed_badges"]) != sorted(new["badge_labels"]):
                differences.append("badge_label_text")
        counts.update(differences)
        per_photo[path] = {"original": old, "mini": None if new is None else
                           {k: new[k] for k in ("decision", "status", "badge_labels", "machine_rank")},
                           "differences": differences}
    return {"original_rows": len(original), "mini_rows": len(mini),
            "original_decisions": dict(Counter(r["decision"] for r in original.values())),
            "mini_decisions": dict(Counter(r["decision"] for r in mini.values())),
            "differing_path_counts": dict(counts), "original_groups_by_member_paths": old_groups,
            "mini_groups_by_member_paths": new_groups, "per_photo": per_photo}


def write_json(directory, name, data):
    path = directory / name
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                    encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("validation_repo", type=Path)
    parser.add_argument("--output-dir", type=Path, default=REPO / "docs" / "qa")
    args = parser.parse_args()
    research, out = args.validation_repo.resolve(), args.output_dir.resolve()
    check(not out.is_relative_to(research), "Output must be outside the archived research repository")
    gold = research / "03_GOLDEN_MASTER"
    manifest_file = gold / "original_same_dataset_manifest.json"
    check(sha(manifest_file) == MANIFEST_SHA, "Unexpected original CM14 manifest")
    manifest = read(manifest_file)
    files = {"input_manifest_sha256": gold / "same_dataset_inputs.json",
             "settings_sha256": gold / "same_dataset_settings.json",
             "capture_sha256": research / manifest["observed_original_output_path"]}
    original = read(files["capture_sha256"])
    timestamps = gold / "same_dataset_timestamps.json"
    snapshot = research / manifest["snapshot_path"]
    expected, times = read(files["input_manifest_sha256"])["files"], read(timestamps)
    def verify_archive():
        for key, path in files.items():
            check(sha(path) == manifest[key], "Mismatched archived evidence: " + key)
        for state in original["ui_states"].values():
            check(sha(research / state["path"]) == state["sha256"], "Mismatched captured screenshot")
        verify_inputs(snapshot, expected, times)
    verify_archive()
    before = source_files()
    head = git(REPO, "rev-parse", "HEAD")
    with TemporaryDirectory(prefix="otis-culling-replay-") as private:
        replay = run_ui(snapshot, read(files["settings_sha256"]), Path(private))
    verify_archive()
    check(source_files() == before and git(REPO, "rev-parse", "HEAD") == head,
          "Application sources changed during replay")
    photo_paths = {name for name in expected if Path(name).suffix.lower() != ".xmp"}
    check(set(replay["per_photo_results"]) <= photo_paths, "Unexpected paths outside the fixture photo set")
    replay.update({
        "scenario": manifest["scenario_id"], "status": "COMPLETE", "utc": datetime.now(timezone.utc).isoformat(),
        "entry": "MainWindow.show/set_source_folder/start_analysis; PreviewWorker and AnalysisWorker; no transfer",
        "git_head": head, "research_git_head": git(research, "rev-parse", "HEAD"),
        "source_sha256": hashlib.sha256(json.dumps(before, sort_keys=True).encode()).hexdigest(),
        "source_files_sha256": before, "dataset_path": manifest["snapshot_path"], "fixture_photo_count": len(photo_paths),
        "original_manifest_sha256": MANIFEST_SHA, "original_exe_sha256_recorded": manifest["original_app_sha256"],
        "archive_sha256": {k: manifest[k] for k in files}, "timestamps_sha256": sha(timestamps),
        "verified_before_and_after": {"physical_inputs": len(expected), "original_screenshots": len(original["ui_states"]),
                                      "input_content_and_mtime": True, "source_content_unchanged": True},
    })
    comparison = compare(original["per_photo_results"], replay["per_photo_results"])
    comparison.update({"scenario": manifest["scenario_id"], "mini_git_head": head,
                       "original_provider": manifest["provider"], "original_dpi": manifest["dpi"],
                       "mini_qt_platform": replay["platform"], "strict_parity": "BLOCKED_ENVIRONMENT",
                       "badge_comparison": "Literal visible original labels vs current mini UI badge labels.",
                       "ground_truth": "No independent face, eye or decision labels in this synthetic fixture."})
    out.mkdir(parents=True, exist_ok=True)
    write_json(out, REPLAY, replay)
    comparison["replay_sha256"] = sha(out / REPLAY)
    write_json(out, COMPARISON, comparison)
    print(json.dumps({k: comparison[k] for k in ("original_rows", "mini_rows", "mini_decisions",
                                                  "differing_path_counts", "mini_git_head")}, indent=2))


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
