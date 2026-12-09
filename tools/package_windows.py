"""Build a Windows x64 DEV_CANDIDATE using the shared checkout models."""
from __future__ import annotations

import argparse
from datetime import UTC, datetime
from hashlib import file_digest, sha256
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import runpy
import subprocess
import sys
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements-windows-build.txt"
SPEC = ROOT / "OTIS_CULLING.spec"
MODEL_ROOT = ROOT / "assets" / "models"
MODEL_HASH = "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
EXE_NAME = "OTIS_CULLING.exe"
DML_WHEEL = ROOT / "build/v11-runtime-wheels/onnxruntime_directml-1.24.4-cp312-cp312-win_amd64.whl"
DML_WHEEL_SHA = "f2ecb68b7b7b259d2ef3112ae760149f9b5a1e7c0fbb73d539da6250a648a614"
DML_NATIVE = ("DirectML.dll", "onnxruntime.dll", "onnxruntime_pybind11_state.pyd",
              "onnxruntime_providers_shared.dll")


def verify_runtime_backend():
    import onnxruntime as ort
    active = os.environ.get("OTIS_V11_DML_BUILD") == "1"
    providers = ort.get_available_providers()
    if not active:
        if "DmlExecutionProvider" in providers or "CUDAExecutionProvider" in providers:
            raise RuntimeError("Unrequested GPU runtime in CPU candidate")
        return {"distribution":"onnxruntime", "providers":providers, "native_sha256":{}}
    overlay=ROOT / "build/v11-dml-runtime"
    if (metadata.version("onnxruntime-directml") != "1.24.4" or ort.__version__ != "1.24.4"
        or not Path(ort.__file__).resolve().is_relative_to(overlay.resolve())
        or not {"CPUExecutionProvider","DmlExecutionProvider"}.issubset(providers)
        or digest(DML_WHEEL)!=DML_WHEEL_SHA):
        raise RuntimeError("DirectML overlay identity/version mismatch")
    native={}
    with zipfile.ZipFile(DML_WHEEL) as wheel:
        for name in DML_NATIVE:
            member="onnxruntime/capi/"+name
            expected=sha256(wheel.read(member)).hexdigest()
            if digest(overlay/member)!=expected:
                raise RuntimeError("DirectML overlay native digest mismatch: "+name)
            native[name]=expected
    return {"distribution":"onnxruntime-directml","version":"1.24.4","providers":providers,
            "wheel_sha256":DML_WHEEL_SHA,"native_sha256":native}


def verify_packaged_backend(exe,backend):
    from PyInstaller.archive.readers import CArchiveReader
    archive=CArchiveReader(str(exe))
    for name,expected in backend["native_sha256"].items():
        matches=[k for k in archive.toc if k.replace("\\","/").rsplit("/",1)[-1].lower()==name.lower()]
        if len(matches)!=1 or sha256(archive.extract(matches[0])).hexdigest()!=expected:
            raise RuntimeError("Missing/mixed packaged DirectML native payload: "+name)

MODEL_FILES = (
    "face_landmarker.task", "face_landmarker.task.manifest.json",
    "LICENSE-Apache-2.0.txt", "NOTICE.txt", "PROVENANCE.json",
)


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


# The released executable is committed at the repository root. Rebuilding it
# replaces that file, so it is not treated as a build input.
RELEASED_EXE = ":(exclude)OTIS_CULLING.exe"


def tracked_changes():
    return git("status", "--porcelain", "--untracked-files=no", "--", ".", RELEASED_EXE)


def git(*args):
    return subprocess.check_output(
        ["git", "-C", str(ROOT), *args], text=True, encoding="utf-8"
    ).strip()


def verify_build_inputs():
    if platform.system() != "Windows" or platform.machine().upper() != "AMD64":
        raise RuntimeError("A Windows AMD64 build environment is required")
    if platform.python_version() != "3.12.10":
        raise RuntimeError("CPython 3.12.10 is required by the Windows build lock")
    pins = dict(
        line.split("==", 1) for line in LOCK.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    )
    for name, expected in pins.items():
        if metadata.version(name) != expected:
            raise RuntimeError(f"Build dependency version differs from lock: {name}=={expected}")
    import cv2
    expected_cv2 = ".".join(pins["opencv-contrib-python"].split(".")[:3])
    if cv2.__version__ != expected_cv2:
        raise RuntimeError("The pinned OpenCV contrib wheel must own the imported cv2 module")

    manifest = json.loads((MODEL_ROOT / "face_landmarker.task.manifest.json").read_text(encoding="utf-8"))
    provenance = json.loads((MODEL_ROOT / "PROVENANCE.json").read_text(encoding="utf-8"))
    assets = {name: digest(MODEL_ROOT / name) for name in MODEL_FILES}
    license_bytes = (MODEL_ROOT / "LICENSE-Apache-2.0.txt").read_bytes()
    # Git for Windows may check out CRLF text; compare the published LF hash.
    canonical_license_hash = sha256(license_bytes.replace(b"\r\n", b"\n")).hexdigest()
    if (
        assets["face_landmarker.task"] != MODEL_HASH
        or manifest["sha256"] != MODEL_HASH
        or provenance["sha256"] != MODEL_HASH
        or manifest["license"] != "Apache-2.0"
        or provenance["license_sha256"] != canonical_license_hash
        or provenance["automatic_rejection_allowed"] is not False
    ):
        raise RuntimeError("Pinned model, provenance or license verification failed")
    return pins, assets


def verify_runtime_assets():
    """Pin the existing local runtime set and the separately licensed SFace addition."""
    sys.path.insert(0, str(ROOT / "src"))
    from otis_culling.models import pilot_assets, variant_landmarks, face_parsing
    from otis_culling.models.face_identity import MODEL_NAME, MODEL_SHA, PREPROCESS
    from otis_culling.models.manifest import verify_model_manifest
    runtime = ROOT / "models"
    expected = dict(pilot_assets.REFERENCE_FILES.values())
    expected.update(variant_landmarks.MODELS)
    expected[face_parsing.MODEL_NAME] = face_parsing.MODEL_SHA256
    expected[MODEL_NAME] = MODEL_SHA
    for name, pinned in expected.items():
        if digest(runtime / name) != pinned:
            raise RuntimeError(f"Runtime model hash mismatch: {name}")
    model = runtime / MODEL_NAME
    auth = verify_model_manifest(model)
    provenance = json.loads((runtime / "SFACE-PROVENANCE.json").read_text(encoding="utf-8"))
    license_hash = sha256((runtime / "SFACE-LICENSE.txt").read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    if (not auth.approved or not auth.manifest or auth.manifest.sha256 != MODEL_SHA
            or auth.manifest.preprocess_version != PREPROCESS or auth.manifest.license != "Apache-2.0"
            or provenance.get("model_sha256") != MODEL_SHA
            or provenance.get("license_sha256") != license_hash
            or license_hash != "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"):
        raise RuntimeError("SFace model provenance/license verification failed")
    names = list(expected) + [MODEL_NAME+".manifest.json","SFACE-LICENSE.txt","SFACE-PROVENANCE.json"]
    return {name: digest(runtime / name) for name in sorted(names)}


def verify_shared_model_layout(exe, resolver):
    """Check the actual frozen resolver without starting the application."""
    from unittest.mock import patch

    local = exe.parent / "models"
    if local.exists() or local.is_symlink() or local.is_junction():
        raise RuntimeError("DEV_CANDIDATE must not contain a local models directory")
    with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(exe)), patch.dict(os.environ):
        os.environ.pop("OTIS_CULLING_MODELS", None)
        if resolver() != (ROOT / "models").resolve():
            raise RuntimeError("DEV_CANDIDATE does not resolve the shared checkout models")
    return Path(os.path.relpath(ROOT / "models", exe.parent)).as_posix()


def inspect_archive(exe, assets):
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(exe))
    entries = {name.replace("\\", "/"): name for name in archive.toc}
    asset_prefix = "assets/models/"
    bundled_assets = {name.removeprefix(asset_prefix) for name in entries if name.startswith(asset_prefix)}
    if bundled_assets != set(assets):
        raise RuntimeError("Unexpected set of packaged model files")
    for name, expected in assets.items():
        packaged = archive.extract(entries[asset_prefix + name])
        if sha256(packaged).hexdigest() != expected:
            raise RuntimeError(f"Packaged model asset hash differs: {name}")

    native = {
        "rawpy_extension": [entry for entry in entries if entry.startswith("rawpy/_rawpy.") and entry.endswith(".pyd")],
        "libraw": [entry for entry in entries if entry.lower().endswith("/raw_r.dll") or entry.lower() == "raw_r.dll"],
        "onnxruntime": [entry for entry in entries if entry.lower().endswith("/onnxruntime_pybind11_state.pyd")],
        "mediapipe": [entry for entry in entries if entry.lower().endswith("/libmediapipe.dll")],
    }
    if not all(native.values()):
        raise RuntimeError(f"Missing native payload: {native}")
    pyz_name = next(name for name in archive.toc if name.lower().endswith(".pyz"))
    pyz = archive.open_embedded_archive(pyz_name)
    modules = pyz.toc
    for module in ("otis_culling.models.isolated_face", "otis_culling.models.embeddings", "onnxruntime",
                   "mediapipe.tasks.python.vision.face_landmarker",
                   "otis_culling.models.face_identity", "otis_culling.storage.identity_cache",
                   "otis_culling.culling.delivery_context", "otis_culling.models.installed"):
        if module not in modules:
            raise RuntimeError(f"Missing packaged Python module: {module}")
    resolver_namespace = {"__name__": "otis_frozen_model_layout_check"}
    exec(pyz.extract("otis_culling.models.installed"), resolver_namespace)
    shared_path = verify_shared_model_layout(exe, resolver_namespace["model_directory"])
    return native, shared_path


def signature_status(exe):
    # Pass the candidate path as an environment value to avoid shell interpolation.
    env = dict(os.environ, OTIS_CULLING_CANDIDATE_SIGNATURE_PATH=str(exe))
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "(Get-AuthenticodeSignature -LiteralPath $env:OTIS_CULLING_CANDIDATE_SIGNATURE_PATH).Status.ToString()"],
        env=env, text=True, capture_output=True, check=True,
    )
    return result.stdout.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist-dir", type=Path, help="A new candidate directory under this worktree's dist")
    args = parser.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if runpy.run_path(str(ROOT / "src/otis_culling/__init__.py"))["__version__"] != version:
        parser.error("Runtime and package versions must agree")
    revision = git("rev-parse", "HEAD")
    if tracked_changes():
        parser.error("Commit tracked build inputs before producing an addressed candidate")
    dist_root = ROOT / "dist"
    out = (args.dist_dir or dist_root / f"windows-{revision[:12]}").resolve()
    if not out.is_relative_to(dist_root.resolve()) or out == dist_root.resolve():
        parser.error("Candidate output must be a subdirectory of this worktree's dist")
    out.mkdir(parents=True, exist_ok=False)
    exe = out / EXE_NAME
    work = ROOT / "build" / out.name
    report = {
        "status": "BUILD_STARTED",
        "started_at_utc": datetime.now(UTC).isoformat(),
        "source_git_commit": revision,
        "source_date_epoch": git("show", "-s", "--format=%ct", revision),
        "version": version,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "spec_sha256": digest(SPEC),
        "dependency_lock_sha256": digest(LOCK),
        "native_gui_smoke": "NOT_RUN",
        "build_mode": "DEV_CANDIDATE",
        "runtime_model_layout": "SHARED_CHECKOUT",
    }
    try:
        pins, assets = verify_build_inputs()
        backend=verify_runtime_backend()
        report["runtime_backend"]=backend
        runtime_assets = verify_runtime_assets()
        report["runtime_model_sha256"] = runtime_assets
        report["dependency_versions"] = pins
        report["model_asset_sha256"] = assets
        env = dict(os.environ, PYTHONHASHSEED="0", SOURCE_DATE_EPOCH=report["source_date_epoch"])
        subprocess.run(
            [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
             "--distpath", str(out), "--workpath", str(work), str(SPEC)],
            cwd=ROOT, env=env, check=True,
        )
        if git("rev-parse", "HEAD") != revision or tracked_changes():
            raise RuntimeError("Checkout changed during the build")
        native, shared_path = inspect_archive(exe, assets)
        verify_packaged_backend(exe,backend)
        if verify_runtime_assets() != runtime_assets:
            raise RuntimeError("Shared runtime model files changed during the build")
        report["archive_native_entries"] = native
        report["runtime_model_relative_path"] = shared_path
        report.update(
            status="PACKAGE_CONTENTS_VERIFIED", exe=exe.name, exe_sha256=digest(exe),
            exe_size_bytes=exe.stat().st_size, authenticode_status=signature_status(exe),
        )
    except Exception as exc:
        report.update(status="FAILED", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        report["finished_at_utc"] = datetime.now(UTC).isoformat()
        (out / "build-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=True))


if __name__ == "__main__":
    main()
