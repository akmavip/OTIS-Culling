"""Synthetic preflight coverage for the partial native collector; no GUI launches."""

from pathlib import Path
import sys
from zipfile import ZipFile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    from tools import qa_v5 as qa
    from tools.eval import run_folder, verify_v5_smoke

    root = tmp_path / ("a" * 32)
    build = root / "runs" / "build"
    install = build / "verified-install"
    candidate = install / "OTIS_CULLING.exe"
    candidate.parent.mkdir(parents=True)
    candidate.write_bytes(b"synthetic artifact, never executed")
    exe_sha = qa.digest(candidate)
    sidecars = {}
    for name in verify_v5_smoke.MODEL_FILES.values():
        path = install / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(name.encode())
        sidecars[name] = qa.digest(path)
    source_commit = "b" * 40
    qa.atomic_json(build / "build-report.json", dict(status="PACKAGE_CONTENTS_VERIFIED",
                   source_git_commit=source_commit, exe_sha256=exe_sha))
    qa.atomic_json(build / "receipt.json", dict(status="PASS", diagnostic="", exit_code=0,
                   remaining_owned_pids=[], **{"pass": True}))
    provenance = dict(status="PACKAGE_AND_RELOCATION_VERIFIED", relocated_candidate=str(candidate),
                      source_commit=source_commit, exe_sha256=exe_sha, exe_size_bytes=candidate.stat().st_size,
                      build_report_sha256=qa.digest(build / "build-report.json"),
                      receipt_sha256=qa.digest(build / "receipt.json"), sidecar_model_sha256=sidecars)
    qa.atomic_json(build / "candidate-provenance.json", provenance)
    subset = root / "subsets" / "subset" / "images"
    subset.mkdir(parents=True)
    photo = subset / "a.jpg"
    photo.write_bytes(b"synthetic image")
    record = qa.file_record(photo, subset)
    subset_receipt = subset.parent / "SUBSET.json"
    qa.atomic_json(subset_receipt, dict(schema=1, records=[record], digest=qa.json_digest([record]),
                                       campaign_digest="synthetic-campaign"))
    data = dict(root=str(root), album=str(tmp_path / "approved"), manifest_digest="synthetic-campaign",
                album_manifest=[record], extra_three_manifest=[], model_manifest=[])
    monkeypatch.setattr(qa, "QA_ROOT", tmp_path)
    monkeypatch.setattr(qa, "load_campaign", lambda _: data)
    monkeypatch.setattr(qa, "validate_campaign_membership", lambda _: None)
    monkeypatch.setattr(run_folder, "folder_members", lambda *_: {photo.name: record})
    run = root / "runs" / "native"
    profile = run / "profile"
    env = {"OTIS_QA_RUN": str(run), "OTIS_QA_CAMPAIGN": str(root), "OTIS_QA_PROFILE": str(profile),
           "LOCALAPPDATA": str(profile / "localappdata"), "APPDATA": str(profile / "appdata"),
           "TEMP": str(run / "temp"), "TMP": str(run / "temp")}
    for key in ("LOCALAPPDATA", "APPDATA", "TEMP"):
        Path(env[key]).mkdir(parents=True)
    bundle = tmp_path / "stages.zip"
    with ZipFile(bundle, "w") as archive:
        for name in ("native_startup_close.py", "native_one_jpeg.py", "native_one_jpeg_folder_recovery.py", "native_copy_one_jpeg.py"):
            archive.writestr(name, "raise AssertionError('preflight must not import the stages')")
    argv = ["--exe", str(candidate), "--expected-sha256", exe_sha, "--album-subset", str(subset),
            "--copy-member", photo.name, "--output", str(run), "--scale", "1.25",
            "--stage-bundle", str(bundle), "--stage-sha256", qa.digest(bundle)]
    return qa, argv, env, subset_receipt, sidecars, install, photo, bundle


def test_ingress_pins_relocated_exe_member_scale_and_bundle_without_launch(inputs):
    from tools.eval import native_v5_collect as collect

    qa, argv, env, *_details, photo, bundle = inputs
    validated = collect.parse_args(argv, env=env)
    assert validated.scale == "1.25"
    assert validated.source == photo
    assert validated.source_sha256 == qa.digest(photo)
    assert validated.stage_bytes == bundle.read_bytes()


@pytest.mark.parametrize("change", ["ordinary_profile", "offscreen", "wrong_hash", "sidecar", "unapproved_member",
                                    "too_many_inputs", "stage_hash", "stage_extra", "scale"])
def test_ingress_rejects_invalid_provenance_before_stage_load(inputs, change):
    from tools.eval import native_v5_collect as collect

    qa, argv, env, subset_receipt, sidecars, install, _photo, bundle = inputs
    if change == "ordinary_profile":
        env["LOCALAPPDATA"] = str(install)
    if change == "offscreen":
        env["QT_QPA_PLATFORM"] = "offscreen"
    if change == "wrong_hash":
        argv[argv.index("--expected-sha256") + 1] = "0" * 64
    if change == "sidecar":
        (install / next(iter(sidecars))).write_bytes(b"different")
    if change == "unapproved_member":
        argv[argv.index("--copy-member") + 1] = "another.jpg"
    if change == "too_many_inputs":
        receipt = qa.read_json(subset_receipt)
        receipt["records"] *= 25
        qa.atomic_json(subset_receipt, receipt)
    if change == "stage_hash":
        argv[argv.index("--stage-sha256") + 1] = "0" * 64
    if change == "stage_extra":
        with ZipFile(bundle, "a") as archive:
            archive.writestr("shadow.py", "raise AssertionError")
        argv[argv.index("--stage-sha256") + 1] = qa.digest(bundle)
    if change == "scale":
        argv[argv.index("--scale") + 1] = "1.75"
    with pytest.raises((ValueError, SystemExit)):
        collect.parse_args(argv, env=env)


@pytest.fixture
def observed_copy():
    renderer = 33
    return {"status": "PASS", "analysis_status": "PASS", "copy_status": "PASS",
             "copy_modals_closed": True, "copy_survived_natural_close": True, "unchanged_fixture": True,
             "unchanged_exe": True, "remaining_owned_pids": [], "unverified_child_pids": [], "bootloader_pid": 22,
             "window": {"pid": renderer, "visible": True, "responsive_to_wm_null": True},
             "close_request": {"method": "WM_CLOSE", "renderer_pid": renderer},
             "processes": [{"pid": 22, "exit_code": 0}, {"pid": renderer, "parent_pid": 22, "exit_code": 0}],
             "persisted_snapshot": {"total": 1, "status": "OK"},
             "uia": {"source_path": {"action": "UIA ValuePattern readback"}},
             "copy_uia": {"verified_preview": {"mode": "COPY"}, "dry_run_destination_empty": True,
                          "explicit_confirmation": {"action": "InvokePattern"},
                          "explicit_approval": {"action": "InvokePattern"}},
             "copy_result": {"status": "COMMITTED"}}


def test_partial_observed_copy_does_not_satisfy_full_acceptance(observed_copy):
    from tools.eval import native_v5_collect as collect, verify_v5_smoke

    measurements = collect.stage_coverage(observed_copy)
    assert all(item == "PASS" for item in measurements["diagnostic_stages"].values())
    assert measurements["full_native_e2e"] == "NOT_VERIFIED"
    assert measurements["scope"] == "partial-diagnostic"
    assert measurements["required_assertions"] == {key: "NOT_VERIFIED" for key in verify_v5_smoke.REQUIRED_ASSERTIONS}
    observed_copy["processes"][1]["exit_code"] = 5
    assert collect.stage_coverage(observed_copy)["diagnostic_stages"]["natural_process_exit"] == "NOT_VERIFIED"


def test_final_identity_mismatch_invalidates_diagnostic_passes(inputs, observed_copy, monkeypatch):
    from tools.eval import native_v5_collect as collect

    qa, argv, env, *_ = inputs
    args = collect.parse_args(argv, env=env)
    qa.atomic_json(args.output / collect.PROBE_REPORT, observed_copy)
    monkeypatch.setattr(collect, "parse_args", lambda _: args)
    monkeypatch.setattr(collect, "collect", lambda _: 0)

    def mismatched_identity(*_):
        raise ValueError("candidate process identity differs")

    monkeypatch.setattr(collect, "check_result", mismatched_identity)
    assert collect.main(argv) == 2
    report = qa.read_json(args.output / collect.REPORT)
    assert report["status"] == "INCOMPLETE"
    assert report["error"] == "candidate process identity differs"
    assert report["probe_report_sha256"] == qa.digest(args.output / collect.PROBE_REPORT)
    assert set(report["diagnostic_stages"].values()) == {"NOT_VERIFIED"}


@pytest.mark.parametrize("powershell", [False, True], ids=["direct-python", "powershell"])
def test_wrapper_must_be_the_owning_native_campaign_run(inputs, monkeypatch, powershell):
    from tools.eval import native_v5_collect as collect

    qa, argv, env, *_ = inputs
    args = collect.parse_args(argv, env=env)
    flags = ["run", "--campaign", str(args.campaign), "--name", args.output.name, "--native", "--timeout", "300"]
    if powershell:
        flags += ["--powershell"]
        child = [str(collect.REPO / "tools" / "eval" / "native_v5_smoke.ps1"), "-Output", str(args.output)]
        prefix = ["powershell.exe", "-NoProfile", "-File"]
    else:
        child = [str(collect.REPO / "tools" / "eval" / "native_v5_collect.py"), "--output", str(args.output)]
        prefix = [qa.sys.executable]
    wrapper = ["python.exe", "-B", str(collect.REPO / "tools" / "qa_v5.py"), *flags, "--", *child]
    assert collect.is_native_wrapper(wrapper, collect.REPO, args.campaign, args.output.name)
    assert not collect.is_native_wrapper(wrapper, collect.REPO, args.campaign, "another-run")
    assert not collect.is_native_wrapper(wrapper, collect.REPO, args.campaign.parent, args.output.name)
    cloned_wrapper = [*wrapper[:wrapper.index("--")], "--reuse-profile", "parent", "--", *child]
    assert not collect.is_native_wrapper(cloned_wrapper, collect.REPO, args.campaign, args.output.name)
    wrapper.remove("--native")
    wrapper.append("--native")
    assert not collect.is_native_wrapper(wrapper, collect.REPO, args.campaign, args.output.name)

    captured = []
    monkeypatch.setattr(qa, "interactive_desktop", lambda: True)
    monkeypatch.setattr(qa, "current_identity", lambda _: {})
    monkeypatch.setattr(qa, "prepare_run", lambda *_, **__: (args.output, {}, {}))
    monkeypatch.setattr(qa, "run_child", lambda cmd, *_, **__: captured.append(cmd) or {})
    monkeypatch.setattr(qa, "finalize_receipt", lambda *_, **__: {"status": "PASS", "exit_code": 0, "pass": True})
    assert qa.main([*flags, "--", *child]) == 0
    assert captured == [[*prefix, *child]]
