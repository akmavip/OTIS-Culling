# -*- mode: python ; coding: utf-8 -*-
"""Windows x64 one-file build of OTIS_CULLING.exe."""
from pathlib import Path
from packaging.version import Version
import tomllib

from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs, copy_metadata
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable,
    VarFileInfo, VarStruct, VSVersionInfo,
)

root = Path(SPECPATH).resolve()
models = root / "assets" / "models"
model_files = (
    "face_landmarker.task",
    "face_landmarker.task.manifest.json",
    "LICENSE-Apache-2.0.txt",
    "NOTICE.txt",
    "PROVENANCE.json",
)
datas = [(str(models / name), "assets/models") for name in model_files]
brand_icon = root / "src" / "otis_culling" / "desktop" / "assets" / "otis.ico"
datas.append((str(brand_icon), "otis_culling/desktop/assets"))
migration_dir = root / "src" / "otis_culling" / "storage" / "migrations"
datas.extend((str(path), "otis_culling/storage/migrations") for path in sorted(migration_dir.glob("*.sql")))
binaries = []
hiddenimports = ["otis_culling.models.isolated_face"]
for package in ("rawpy", "mediapipe"):
    native_data, native_binaries, modules = collect_all(
        package, filter_submodules=lambda name: ".test" not in name
    )
    datas.extend(native_data)
    binaries.extend(native_binaries)
    hiddenimports.extend(modules)
    datas.extend(copy_metadata(package))
binaries.extend(collect_dynamic_libs("onnxruntime"))

a = Analysis(
    [str(root / "launch.py")],
    pathex=[str(root / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    optimize=0,
)
archive = PYZ(a.pure)
version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
win_version = (Version(version).release + (0, 0, 0, 0))[:4]
version_info = VSVersionInfo(
    FixedFileInfo(filevers=win_version, prodvers=win_version),
    [
        StringFileInfo([StringTable("040904B0", [
            StringStruct("FileDescription", "OTIS_CULLING"),
            StringStruct("FileVersion", version),
            StringStruct("OriginalFilename", "OTIS_CULLING.exe"),
            StringStruct("ProductName", "OTIS_CULLING"),
            StringStruct("ProductVersion", version),
        ])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)
exe = EXE(
    archive, a.scripts, a.binaries, a.datas, [],
    name="OTIS_CULLING",
    version=version_info,
    icon=str(brand_icon),
    debug=False,
    strip=False,
    upx=False,
    console=False,
)
