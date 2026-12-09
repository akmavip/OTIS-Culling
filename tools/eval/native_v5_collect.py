"""Collect a partial Task 5.6 receipt from one approved JPEG in a native QA run."""

import argparse
from hashlib import sha256
from importlib import import_module
from io import BytesIO
from itertools import islice
import os
from pathlib import Path
import re
import sys
from zipfile import BadZipFile, ZipFile

import psutil

REPO = Path(__file__).resolve().parents[2]
if __package__ in (None, ""):
    sys.path.insert(0, str(REPO))
from tools import qa_v5 as qa
from tools.eval import run_folder, verify_v5_smoke


STAGES = ("native_startup_close", "native_one_jpeg", "native_one_jpeg_folder_recovery", "native_copy_one_jpeg")
REPORT = "native-stage-coverage.json"
PROBE_REPORT = "native-copy-one-jpeg.json"
BUNDLE = "native-stage-bundle.zip"
MAX_BUNDLE = 256 * 1024
MAX_SUBSET = 24


def require(condition, message):
    if not condition:
        raise ValueError(message)


def path(value, *, directory=False):
    require(value and Path(value).is_absolute(), "expected an absolute QA path")
    resolved = run_folder.regular_path(value)
    require(resolved.is_dir() if directory else resolved.is_file(), f"invalid QA path: {resolved}")
    return resolved


def isolated_run(output, env):
    root = qa.assert_campaign_path(path(env.get("OTIS_QA_CAMPAIGN"), directory=True))
    run = path(env.get("OTIS_QA_RUN"), directory=True)
    require(run.parent == root / "runs" and path(output, directory=True) == run, "output must be the current QA run")
    qa.safe_name(run.name)
    profile = path(env.get("OTIS_QA_PROFILE"), directory=True)
    require(profile == run / "profile" and not env.get("OTIS_QA_PARENT") and not env.get("QT_QPA_PLATFORM"),
            "use the native QA wrapper with a fresh profile")
    for key, expected in {"LOCALAPPDATA": profile / "localappdata", "APPDATA": profile / "appdata",
                          "TEMP": run / "temp", "TMP": run / "temp"}.items():
        actual = path(env.get(key), directory=True)
        require(actual == expected and not any(actual.iterdir()), f"unsafe or nonempty QA directory: {key}")
    require(set(profile.iterdir()) == {profile / "localappdata", profile / "appdata"}, "profile is not fresh")
    for name in (REPORT, PROBE_REPORT, BUNDLE, "native-result.json", "synthetic-home", "synthetic-export"):
        require(not (run / name).exists() and not qa.reparse(run / name), f"choose a fresh QA run: {name}")
    return root, run, profile


def verify_candidate(campaign, value, expected):
    candidate = path(value)
    install, build = candidate.parent, candidate.parent.parent
    require(candidate.name == "OTIS_CULLING.exe" and install.name == "verified-install"
            and build.parent == campaign / "runs", "candidate must be the separately verified relocated build")
    qa.safe_name(build.name)
    provenance_file = path(build / "candidate-provenance.json")
    provenance = qa.read_json(provenance_file)
    require(provenance.get("status") == "PACKAGE_AND_RELOCATION_VERIFIED"
            and path(provenance.get("relocated_candidate")) == candidate
            and re.fullmatch(r"[0-9a-f]{40}", provenance.get("source_commit", ""))
            and re.fullmatch(r"[0-9a-f]{64}", expected)
            and provenance.get("exe_size_bytes") == candidate.stat().st_size
            and provenance.get("exe_sha256") == expected == qa.digest(candidate), "candidate identity mismatch")
    report_path, receipt_path = path(build / "build-report.json"), path(build / "receipt.json")
    require(qa.digest(report_path) == provenance.get("build_report_sha256")
            and qa.digest(receipt_path) == provenance.get("receipt_sha256"), "candidate build evidence changed")
    report, receipt = qa.read_json(report_path), qa.read_json(receipt_path)
    require(report.get("status") == "PACKAGE_CONTENTS_VERIFIED" and report.get("exe_sha256") == expected
            and report.get("source_git_commit") == provenance["source_commit"] and verify_v5_smoke._clean_exit(receipt),
            "candidate build did not verify and exit cleanly")
    sidecars = provenance.get("sidecar_model_sha256")
    require(isinstance(sidecars, dict) and set(sidecars) == set(verify_v5_smoke.MODEL_FILES.values()),
            "candidate sidecar inventory is incomplete")
    verify_sidecars(candidate, sidecars)
    return candidate, provenance, qa.digest(provenance_file)


def verify_sidecars(candidate, sidecars):
    for file, expected in sidecars.items():
        require(qa.digest(path(candidate.parent / file)) == expected, f"candidate sidecar changed: {file}")


def select_member(campaign, value, member):
    subset = path(value, directory=True)
    require(subset.name == "images" and subset.parent.parent == campaign / "subsets", "use an approved campaign subset")
    qa.safe_name(subset.parent.name)
    subset_receipt = path(subset.parent / "SUBSET.json")
    require(subset_receipt.stat().st_size <= MAX_BUNDLE, "subset manifest is too large")
    records = qa.read_json(subset_receipt).get("records")
    require(isinstance(records, list) and 1 <= len(records) <= MAX_SUBSET, "subset must have 1 to 24 approved JPEGs")
    require(len(list(islice(qa.regular_files(subset), MAX_SUBSET + 1))) == len(records), "subset inventory differs")
    data = qa.load_campaign(campaign)
    qa.validate_campaign_membership(data)
    members = run_folder.folder_members(campaign, data, subset)
    require(member in members, "COPY member is missing from the verified subset")
    source = path(subset / run_folder.safe_relative(member))
    require(source.suffix.lower() in {".jpg", ".jpeg"}, "COPY member must be a JPEG")
    source_hash = members[member]["sha256"]
    require(qa.digest(source) == source_hash, "COPY member changed")
    return subset, source, source_hash, qa.digest(subset_receipt)


def verified_bundle(value, expected):
    archive = path(value)
    with archive.open("rb") as stream:
        contents = stream.read(MAX_BUNDLE + 1)
    require(len(contents) <= MAX_BUNDLE and sha256(contents).hexdigest() == expected, "unexpected stage bundle hash or size")
    try:
        with ZipFile(BytesIO(contents)) as zipped:
            files = zipped.infolist()
            require(sorted(file.filename for file in files) == sorted(f"{name}.py" for name in STAGES)
                    and sum(file.file_size for file in files) <= MAX_BUNDLE and zipped.testzip() is None,
                    "stage bundle inventory is invalid")
    except (BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ValueError("stage bundle is invalid") from exc
    return contents


def parse_args(argv, *, env=None):
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("exe", "expected-sha256", "album-subset", "copy-member", "output", "stage-bundle", "stage-sha256"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--scale", required=True, choices=("1", "1.25"))
    args = parser.parse_args(argv)
    args.campaign, args.output, args.profile = isolated_run(args.output, env)
    args.exe, args.provenance, args.provenance_sha256 = verify_candidate(args.campaign, args.exe, args.expected_sha256)
    args.album_subset, args.source, args.source_sha256, args.subset_sha256 = select_member(
        args.campaign, args.album_subset, args.copy_member)
    args.stage_bytes = verified_bundle(args.stage_bundle, args.stage_sha256)
    return args


def stage_coverage(probe):
    window = probe.get("window", {})
    renderer = window.get("pid")
    bootloader = probe.get("bootloader_pid")
    processes = {row["pid"]: row for row in probe.get("processes", [])}
    owned = (type(renderer) is int and renderer > 0 and type(bootloader) is int and bootloader > 0
             and renderer != bootloader and bootloader in processes
             and processes.get(renderer, {}).get("parent_pid") == bootloader)
    started = owned and window.get("visible") is True and window.get("responsive_to_wm_null") is True
    picker = started and probe.get("uia", {}).get("source_path", {}).get("action") == "UIA ValuePattern readback"
    snapshot = probe.get("persisted_snapshot", {})
    analyzed = picker and probe.get("analysis_status") == "PASS" and snapshot.get("total") == 1 and snapshot.get("status") == "OK"
    copy = probe.get("copy_uia", {})
    copied = (analyzed and copy.get("verified_preview", {}).get("mode") == "COPY"
              and copy.get("dry_run_destination_empty") is True
              and all(copy.get(key, {}).get("action") == "InvokePattern" for key in ("explicit_confirmation", "explicit_approval"))
              and probe.get("copy_status") == "PASS" and probe.get("copy_result", {}).get("status") == "COMMITTED"
              and probe.get("copy_modals_closed") is True and probe.get("copy_survived_natural_close") is True
              and probe.get("unchanged_fixture") is True)
    closed = (started and probe.get("close_request", {}).get("method") == "WM_CLOSE"
              and probe["close_request"].get("renderer_pid") == renderer
              and probe.get("remaining_owned_pids") == [] and probe.get("unverified_child_pids") == []
              and all(type(row.get("exit_code")) is int and row["exit_code"] == 0 for row in processes.values())
              and probe.get("unchanged_exe") is True)
    stages = dict(native_startup=started, source_picker=picker, single_jpeg_catalog=analyzed,
                  copy_modal_commit=copied, natural_process_exit=closed)
    return {"scope": "partial-diagnostic", "full_native_e2e": "NOT_VERIFIED",
            "diagnostic_stages": {key: "PASS" if value else "NOT_VERIFIED" for key, value in stages.items()},
            "required_assertions": dict.fromkeys(verify_v5_smoke.REQUIRED_ASSERTIONS, "NOT_VERIFIED")}


def is_native_wrapper(argv, cwd, campaign, name):
    for index, item in enumerate(argv[1:], start=1):
        if Path(item).name != "qa_v5.py" or (cwd / item).resolve() != REPO / "tools" / "qa_v5.py":
            continue
        command = argv[index + 1:]
        if not command or command[0] != "run" or "--" not in command:
            return False
        flags = command[1:command.index("--")]
        try:
            return (flags.count("--native") == flags.count("--campaign") == flags.count("--name") == 1
                    and not any(flag == "--reuse-profile" or flag.startswith("--reuse-profile=") for flag in flags)
                    and (cwd / flags[flags.index("--campaign") + 1]).resolve() == campaign
                    and flags[flags.index("--name") + 1] == name)
        except IndexError:
            return False
    return False


def require_native_wrapper(args):
    for ancestor in psutil.Process().parents():
        try:
            if is_native_wrapper(ancestor.cmdline(), Path(ancestor.cwd()), args.campaign, args.output.name):
                return
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    raise ValueError("no matching native QA wrapper owns this collector")


def collect(args):
    require_native_wrapper(args)
    require(qa.interactive_desktop(), "interactive Windows desktop is unavailable")
    require(all(name not in sys.modules for name in STAGES), "native stage modules are already loaded")
    stage_zip = args.output / BUNDLE
    with stage_zip.open("xb") as stream:
        stream.write(args.stage_bytes)
    sys.path.insert(0, str(stage_zip))
    try:
        stage = import_module("native_copy_one_jpeg")
        for name in STAGES:
            require(Path(sys.modules[name].__file__).parent == stage_zip, f"unexpected stage origin: {name}")
    finally:
        sys.path.pop(0)
    for key in ("QT_SCREEN_SCALE_FACTORS", "QT_AUTO_SCREEN_SCALE_FACTOR", "QT_DEVICE_PIXEL_RATIO",
                "QT_ENABLE_HIGHDPI_SCALING", "QT_SCALE_FACTOR_ROUNDING_POLICY"):
        os.environ.pop(key, None)
    os.environ["QT_SCALE_FACTOR"] = args.scale
    stage.one_jpeg.select_source_in_picker = stage.picker.select_source_in_picker
    return stage.one_jpeg.main(
        argv=["--exe", str(args.exe), "--expected-sha256", args.expected_sha256, "--generated-jpeg", str(args.source)],
        verified_input=(args.source, args.source_sha256), after_analysis=stage.copy_one, validate_extra=stage.after_close,
        report_name=PROBE_REPORT, scope="one approved JPEG, owned UIA COPY and natural WM_CLOSE")


def check_result(args, probe):
    expected = str(args.exe)
    boot = [row for row in probe["processes"] if row["pid"] == probe["bootloader_pid"]]
    renderer = [row for row in probe["processes"] if row["pid"] == probe["window"]["pid"]]
    require(len(boot) == len(renderer) == 1 and boot[0]["parent_pid"] == os.getpid()
            and boot[0]["creation_time_filetime"] < renderer[0]["creation_time_filetime"]
            and all(row["exe"] == expected for row in (*boot, *renderer)), "candidate process identity differs")
    target = args.output / "synthetic-export" / "verified-copy" / args.source.name
    clone = args.output / "synthetic-home" / "source" / args.source.name
    copy = probe["copy_result"]
    require(probe["exe_sha256"] == args.expected_sha256 == qa.digest(args.exe)
            and probe["persisted_snapshot"]["source_sha256"] == copy["source_sha256"] == copy["dest_sha256"] == args.source_sha256
            and path(copy["destination"]) == path(target)
            and qa.digest(path(target)) == qa.digest(path(clone)) == qa.digest(path(args.source)) == args.source_sha256,
            "candidate, approved source, or COPY bytes changed")
    verify_sidecars(args.exe, args.provenance["sidecar_model_sha256"])


def main(argv=None):
    try:
        args = parse_args(argv)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        print(f"Native diagnostic preflight rejected: {exc}", file=sys.stderr)
        return 2
    report = {**stage_coverage({}), "status": "INCOMPLETE", "requested_qt_scale_factor": args.scale,
              "candidate": str(args.exe), "candidate_sha256": args.expected_sha256,
              "candidate_source_commit": args.provenance["source_commit"], "candidate_provenance_sha256": args.provenance_sha256,
              "album_subset": str(args.album_subset), "subset_manifest_sha256": args.subset_sha256,
              "copy_member": args.copy_member, "copy_member_sha256": args.source_sha256, "stage_sha256": args.stage_sha256}
    try:
        result = collect(args)
        probe_path = path(args.output / PROBE_REPORT)
        probe = qa.read_json(probe_path)
        report.update(probe_report=PROBE_REPORT, probe_report_sha256=qa.digest(probe_path))
        coverage = stage_coverage(probe)
        require(result == 0 and probe.get("status") == "PASS"
                and set(coverage["diagnostic_stages"].values()) == {"PASS"}, "scoped native checks are incomplete")
        check_result(args, probe)
        report.update(coverage, status="PARTIAL_DIAGNOSTIC_COMPLETE")
    except (ImportError, KeyError, SystemExit, TypeError, ValueError, RuntimeError, OSError) as exc:
        report["error"] = str(exc)
        print(f"Native diagnostic incomplete: {exc}", file=sys.stderr)
    finally:
        qa.atomic_json(args.output / REPORT, report)
    return 0 if report["status"] == "PARTIAL_DIAGNOSTIC_COMPLETE" else 2


if __name__ == "__main__":
    raise SystemExit(main())
