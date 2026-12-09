"""Run a targeted V6 QA command under the existing Windows watchdog."""
from __future__ import annotations

import argparse
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys

from qa_v5 import REPO, atomic_json, digest, git, json_digest, pytest_child, reparse, run_child, safe_name


QA_ROOT = REPO.parent / "OTIS_QA_V6"
PYTEST_FILES = {"tests/unit/test_v6_settings_effect.py", "tests/unit/test_v6_progress.py"}


def prepare_run(campaign: Path, name: str) -> Path:
    campaign = Path(os.path.abspath(campaign))
    if campaign.parent != QA_ROOT:
        raise ValueError(f"campaign must be an immediate child of {QA_ROOT}")
    safe_name(campaign.name)
    run = campaign / "runs" / safe_name(name)
    for directory in (QA_ROOT, campaign, run.parent):
        if reparse(directory) or directory.resolve() != directory:
            raise ValueError(f"unsafe QA directory: {directory}")
        directory.mkdir(exist_ok=True)
    if reparse(run) or run.resolve() != run:
        raise ValueError(f"unsafe run directory: {run}")
    run.mkdir(exist_ok=False)
    return run


def child_env(run: Path, *, unit: bool) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("OTIS_", "PYTEST_")) and key.upper() != "PYTHONHOME"}
    env.update(PYTHONPATH=os.pathsep.join((str(REPO / "src"), str(REPO))),
               PYTHONUTF8="1", PYTHONFAULTHANDLER="1")
    profile = run / "profile"
    for key, path in {"LOCALAPPDATA": profile / "localappdata", "APPDATA": profile / "appdata",
                      "TEMP": run / "temp", "TMP": run / "temp"}.items():
        path.mkdir(parents=True, exist_ok=True)
        env[key] = str(path)
    env.update(OTIS_QA_RUN=str(run), OTIS_QA_PROFILE=str(profile))
    if unit:
        models = run / "empty-models"
        models.mkdir()
        env.update(OTIS_CULLING_MODELS=str(models), QT_QPA_PLATFORM="offscreen")
    else:
        env.pop("QT_QPA_PLATFORM", None)
    return env


def diff_identity() -> dict:
    def git_bytes(*args):
        return subprocess.check_output(["git", "-C", str(REPO), *args])

    untracked = git_bytes("ls-files", "--others", "--exclude-standard", "-z",
                          "--", "src", "tests", "tools", "build.cmd", "OTIS_CULLING.spec")
    files = [name.decode("utf-8") for name in untracked.split(b"\0") if name]
    return {"git_head": git("rev-parse", "HEAD"),
            "diff_sha256": sha256(git_bytes("diff", "--binary", "HEAD", "--")).hexdigest(),
            "untracked_product_sha256": json_digest([(name, digest(REPO / name)) for name in files])}


def validate_selectors(args: list[str]) -> None:
    selectors = [arg for arg in args if arg != "--tb=short"]
    for item in selectors:
        file, marker, node = item.partition("::")
        path = Path(file)
        if (path.is_absolute() or ".." in path.parts or not path.parts
                or path.parts[0] != "tests" or path.suffix != ".py"
                or (not (marker and node) and path.as_posix() not in PYTEST_FILES)):
            raise ValueError(f"expected an exact node or a V6 manifest file: {item}")
    if not selectors:
        raise ValueError("no pytest selectors")


def main(argv=None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv[:1] == ["_pytest_child"]:
        return pytest_child(Path(argv[1]), int(argv[2]), argv[3:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("pytest", "run"))
    parser.add_argument("--campaign", required=True, type=Path)
    parser.add_argument("--name", required=True)
    parser.add_argument("--timeout", required=True, type=int)
    if "--" not in argv:
        parser.error("separate child arguments with --")
    cut = argv.index("--")
    options = parser.parse_args(argv[:cut])
    args = argv[cut + 1:]
    if options.timeout <= 0 or not args:
        parser.error("a positive timeout and child arguments are required")
    unit = options.mode == "pytest"
    try:
        if unit:
            validate_selectors(args)
        run = prepare_run(options.campaign, options.name)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    identity = diff_identity()
    child = ([sys.executable, str(Path(__file__).resolve()), "_pytest_child",
              str(run), str(options.timeout), *args] if unit else args)
    receipt = run_child(child, child_env(run, unit=unit), run, options.timeout,
                        receipt_name="child_receipt.json")
    receipt.update(identity=identity, timeout_s=options.timeout,
                   cleanup_status="CLEANUP_BLOCKED" if receipt["remaining_owned_pids"] else "COMPLETE")
    atomic_json(run / "receipt.json", receipt)
    print(f"{receipt['status']} exit={receipt['exit_code']} duration={receipt['duration_s']:.2f}s "
          f"remaining_owned_pids={receipt['remaining_owned_pids']} {run / 'receipt.json'}")
    return 0 if receipt["pass"] else 124 if receipt["status"] == "TIMEOUT" else 1


if __name__ == "__main__":
    raise SystemExit(main())
