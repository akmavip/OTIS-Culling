"""Explicit, hash-verified migration of legacy development model sidecars.

Default is read-only. --apply removes only identical copies or a verified
junction to the checkout models; never touches EXEs, root assets or running apps.
Run with the pinned build interpreter/dependencies.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from package_windows import ROOT, EXE_NAME, digest, verify_runtime_assets

MARKER = "runtime-model-manifest.json"
ARCHIVED_MARKER = "legacy-runtime-model-manifest.json"
RECEIPT = "SHARED_MODELS_MIGRATION.json"


def active_executables():
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); "
         "$ErrorActionPreference='Stop'; "
         "@(Get-CimInstance Win32_Process -Filter \"Name='OTIS_CULLING.exe'\" | "
         "Select-Object ProcessId,ExecutablePath) | ConvertTo-Json -Compress"],
        capture_output=True, encoding="utf-8", check=True,
    )
    rows = json.loads(result.stdout.strip() or "[]")
    if isinstance(rows, dict):
        rows = [rows]
    if any(not row.get("ExecutablePath") for row in rows):
        raise RuntimeError("Cannot establish active OTIS executable paths; no cleanup")
    return {Path(row["ExecutablePath"]).resolve() for row in rows}


def frozen_resolver(exe):
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(exe))
    name = next(name for name in archive.toc if name.lower().endswith(".pyz"))
    pyz = archive.open_embedded_archive(name)
    namespace = {"__name__": "otis_legacy_layout_check"}
    exec(pyz.extract("otis_culling.models.installed"), namespace)
    return namespace["model_directory"]


def resolve_frozen(exe, resolver, *, hide_marker=False):
    marker = exe.parent / "models" / MARKER
    original = Path.is_file
    def is_file(path):
        return False if hide_marker and path == marker else original(path)
    with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(exe)), patch.dict(os.environ), patch.object(Path, "is_file", is_file):
        os.environ.pop("OTIS_CULLING_MODELS", None)
        return resolver()


def candidates():
    dist = ROOT / "dist"
    for folder, directories, _ in os.walk(dist, followlinks=False):
        base = Path(folder)
        if "models" in directories:
            directories.remove("models")
            yield base / "models"
        directories[:] = [name for name in directories
                          if not (base / name).is_symlink() and not (base / name).is_junction()]


def migrate(local, pinned, apply):
    candidate = local.parent
    exe = candidate / EXE_NAME
    shared = (ROOT / "models").resolve()
    if not exe.is_file():
        raise RuntimeError("No existing EXE to validate")
    if exe.resolve() in active_executables():
        return "SKIPPED_RUNNING", 0
    if (candidate / RECEIPT).exists():
        raise RuntimeError("Existing migration receipt; inspect manually")
    resolver = frozen_resolver(exe)
    before = resolve_frozen(exe, resolver)
    after = resolve_frozen(exe, resolver, hide_marker=True)
    if after != shared:
        raise RuntimeError(f"Embedded resolver does not fall back to shared models: {after}")
    linked = local.is_junction() or local.is_symlink()
    marker = local / MARKER
    archived = candidate / ARCHIVED_MARKER
    files = {}
    size = 0
    if linked:
        if local.resolve() != shared or before != shared or not local.is_junction():
            raise RuntimeError("Unexpected link target/type")
    else:
        if not local.is_dir() or local.resolve() != local:
            raise RuntimeError("Unexpected sidecar location")
        for item in local.iterdir():
            if not item.is_file() or item.is_symlink() or item.is_junction():
                raise RuntimeError(f"Unexpected sidecar entry: {item.name}")
            if item.name == MARKER:
                manifest = json.loads(item.read_text(encoding="utf-8"))
                if manifest.get("sha256") != pinned:
                    raise RuntimeError("Historical manifest hashes differ from verified shared assets")
                if archived.exists():
                    raise RuntimeError("Archive manifest already exists")
                continue
            if item.name not in pinned or digest(item) != pinned[item.name]:
                raise RuntimeError(f"Unverified or different model: {item.name}")
            files[item.name] = pinned[item.name]
            size += item.stat().st_size
    if not apply:
        return "VERIFIED_DRY_RUN", size
    if exe.resolve() in active_executables():
        return "SKIPPED_RUNNING", 0
    if linked:
        # os.rmdir on the junction itself; never recurse into the shared target.
        os.rmdir(local)
    else:
        if marker.is_file():
            marker.rename(archived)  # preserve exact historical manifest bytes
        try:
            if resolve_frozen(exe, resolver) != shared:
                raise RuntimeError("Post-marker resolver check failed")
        except Exception:
            if archived.is_file():
                archived.rename(marker)
            raise
        for name in files:
            (local / name).unlink()
        local.rmdir()
    if local.exists() or resolve_frozen(exe, resolver) != shared:
        raise RuntimeError("Post-migration layout verification failed")
    receipt = dict(version=1, status="SHARED_MODELS_VERIFIED", exe_sha256=digest(exe),
                   shared_model_relative_path=Path(os.path.relpath(shared, candidate)).as_posix(),
                   model_sha256=pinned, removed_duplicate_bytes=size,
                   removed_junction=linked,
                   historical_manifest=ARCHIVED_MARKER if archived.is_file() else None,
                   historical_receipts="Original build-report/SHA256SUMS describe the original package; use this receipt for the new shared layout.")
    (candidate / RECEIPT).write_text(json.dumps(receipt, indent=2)+"\n", encoding="utf-8")
    return "MIGRATED", size


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Remove only verified redundant sidecars")
    args = parser.parse_args()
    pinned = verify_runtime_assets()
    print(f"ROOT_PINNED_FILES={len(pinned)}", flush=True)
    failed = False
    for local in sorted(candidates()):
        try:
            status, size = migrate(local, pinned, args.apply)
            print(f"{status} {local.parent.relative_to(ROOT)} bytes={size}", flush=True)
        except Exception as exc:
            failed = True
            print(f"BLOCKED {local.parent.relative_to(ROOT)}: {type(exc).__name__}: {exc}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
