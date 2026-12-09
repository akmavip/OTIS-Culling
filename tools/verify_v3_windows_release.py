"""Run the Windows release checks serially and persist a receipt after each stage."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def save(path, data):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        temp_path = stream.name
    os.replace(temp_path, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--album", type=Path, required=True)
    parser.add_argument("--legacy-catalog", type=Path, required=True)
    parser.add_argument("--raw-fixtures", type=Path, required=True)
    parser.add_argument("--legacy-full-qa", action="store_true",
                        help="Explicit opt-in for historical full suite, real album and GUI QA; owner approval required")
    opts = parser.parse_args()
    if not opts.legacy_full_qa:
        parser.error("Legacy full QA is disabled by default; read AGENTS.md and the shared execution contract. "
                     "Use --legacy-full-qa only with explicit owner approval.")
    if sys.platform != "win32":
        parser.error("Requires an interactive Windows desktop")
    album, catalog, raw = (p.resolve(strict=True) for p in (opts.album, opts.legacy_catalog, opts.raw_fixtures))
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix=f"qa-{rev[:12]}-", dir=dist))
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"}
    receipt = {"git_revision": rev, "started": datetime.now(timezone.utc).isoformat(), "stages": []}

    def stage(label, command, platform="offscreen"):
        result = {"stage": label, "state": "RUNNING", "log": label + ".log"}
        receipt["stages"].append(result)
        save(out / "receipt.json", receipt)
        print(label, flush=True)
        with (out / result["log"]).open("wb") as log:
            try:
                completed = subprocess.run(command, cwd=ROOT, env={**env, "QT_QPA_PLATFORM": platform},
                                           stdout=log, stderr=subprocess.STDOUT, check=False)
            except OSError as exc:
                result.update(state="ERROR", error=str(exc))
                save(out / "receipt.json", receipt)
                raise
        result.update(state="PASS" if completed.returncode == 0 else "FAIL", exit_code=completed.returncode)
        save(out / "receipt.json", receipt)
        return completed.returncode == 0

    print(out, flush=True)
    py = sys.executable
    stage("regression", [py, "-m", "pytest", "-q", "--tb=short", "--junitxml", str(out/"junit.xml")])
    stage("catalog", [py, "tools/verify_v3_catalog.py", catalog, out/"old-decisions.json"])
    stage("album", [py, "tools/compare_v3_album.py", "v3", album, out/"album-v3.json"])
    stage("desktop", [py, "tools/smoke_v3_windows.py", "--report", out/"desktop.json"], "windows")
    candidate = out / "candidate"
    if stage("build", [py, "tools/package_windows.py", "--dist-dir", candidate]):
        for scale in ("1", "1.25"):
            stage("exe-" + scale, ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                  "-File", "tools/smoke_windows_package.ps1", "-Exe", candidate/"OTIS_CULLING.exe",
                  "-RawFixtures", raw, "-Output", out/f"exe-{scale}.json", "-Python", py,
                  "-QtScaleFactor", scale], "windows")
    passed = all(s["state"] == "PASS" for s in receipt["stages"])
    receipt.update(status="PASS" if passed else "CHECK_FAILED", finished=datetime.now(timezone.utc).isoformat())
    save(out/"receipt.json", receipt)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
