@echo off
rem Build a new DEV_CANDIDATE only. Never install packages or publish an EXE.
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1

set "GPU_RUNTIME="
if /i "%~1"=="--gpu-runtime" if "%~2"=="" set "GPU_RUNTIME=1"
if defined GPU_RUNTIME goto args_ok
if "%~1"=="" goto args_ok
if /i "%~1"=="--help" if "%~2"=="" goto help
if /i "%~1"=="--check" if "%~2"=="" goto args_ok
echo Invalid argument. Use build.cmd --help.
exit /b 2

:args_ok
where git >nul 2>&1 || goto missing_git
set "PYTHONHOME="
set "PYTHONPATH="
set "OTIS_V11_DML_BUILD="
set "PYTHONNOUSERSITE=1"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PATH=%SystemRoot%\System32\WindowsPowerShell\v1.0;%PATH%"
set "PSModulePath="
set "PY=%CD%\.venv-build\Scripts\python.exe"
if not exist "%PY%" goto portable
"%PY%" -B -c "import platform,sys;sys.exit(not (platform.python_version()=='3.12.10' and platform.machine().upper()=='AMD64'))" >nul 2>&1
if not errorlevel 1 goto interpreter_ok

:portable
rem Reuse the existing pinned portable Python and existing build packages.
set "PY=%CD%\build\eta-python\cpython-3.12.10-windows-x86_64-none\python.exe"
if not exist "%PY%" goto missing_env
if not exist "%CD%\.venv-build\Lib\site-packages\" goto missing_env
set "PYTHONPATH=%CD%\.venv-build\Lib\site-packages"
"%PY%" -B -c "import platform,sys;sys.exit(not (platform.python_version()=='3.12.10' and platform.machine().upper()=='AMD64'))" >nul 2>&1
if errorlevel 1 goto missing_env

:interpreter_ok
if defined GPU_RUNTIME (
    if not exist "%CD%\build\v11-dml-runtime\onnxruntime\capi\DirectML.dll" goto missing_env
    set "PYTHONPATH=%CD%\build\v11-dml-runtime;%PYTHONPATH%"
    set "OTIS_V11_DML_BUILD=1"
)
"%PY%" -B -c "import importlib.util,sys;sys.exit(importlib.util.find_spec('PyInstaller') is None)" >nul 2>&1
if errorlevel 1 goto missing_env
set "REV="
for /f "delims=" %%I in ('git rev-parse --short^=12 HEAD 2^>nul') do set "REV=%%I"
if not defined REV goto failed
set "CANDIDATE=dist\dev-candidate-%REV%-%RANDOM%-%RANDOM%"
if exist "%CANDIDATE%" goto failed
if /i "%~1"=="--check" goto check
echo DEV_CANDIDATE: %CD%\%CANDIDATE%
"%PY%" -B tools\package_windows.py --dist-dir "%CANDIDATE%" || goto failed
echo EXE: %CD%\%CANDIDATE%\OTIS_CULLING.exe
echo Build report: %CD%\%CANDIDATE%\build-report.json
exit /b 0

:check
echo CHECK_ONLY: no build, no dependency installation, no file changes.
echo Python: %PY%
echo DEV_CANDIDATE: %CD%\%CANDIDATE%
echo Existing interpreter and PyInstaller found. Full pinned checks run only during build.
exit /b 0

:help
echo Usage: build.cmd [--check ^| --gpu-runtime ^| --help]
echo --gpu-runtime: use the separately installed, digest-verified DirectML overlay.
echo Default: new DEV_CANDIDATE under dist, shared checkout models.
echo --check: check existing interpreter and proposed path without building.
echo No automatic setup, root EXE replacement, candidate deletion or handoff.
exit /b 0

:missing_git
echo Git for Windows is required.
exit /b 1

:missing_env
echo Missing compatible existing Python 3.12.10 x64 or PyInstaller.
echo See SPEC\05_BUILD_KIEM_THU_VA_TAI_TAO.md for explicit setup.
exit /b 1

:failed
echo DEV build failed. Existing EXEs and candidates are preserved.
exit /b 1
