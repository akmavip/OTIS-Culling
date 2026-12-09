"""Record the runtime and checked-out source used by a measurement."""
from datetime import UTC, datetime
from hashlib import sha256
import os
from pathlib import Path
import platform
import subprocess

from PySide6.QtCore import qVersion
import psutil
import otis_culling


def capture_provenance(script):
    script = Path(script).resolve()
    repo = script.parents[1]
    package = Path(otis_culling.__file__).resolve().parent
    tree_digest = sha256()
    sources = sorted(package.rglob("*.py"))
    for path in sources:
        tree_digest.update(path.relative_to(package).as_posix().encode("utf-8"))
        tree_digest.update(b"\0")
        tree_digest.update(sha256(path.read_bytes()).digest())

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True, encoding="utf-8",
        ).strip()

    return {
        "captured_at_utc": datetime.now(UTC).isoformat(),
        "source_git_commit": git("rev-parse", "HEAD"),
        "source_git_dirty_tracked_paths": git("status", "--short", "--untracked-files=no").splitlines(),
        "imported_source_is_checkout": package == repo / "src" / "otis_culling",
        "imported_source_tree_sha256": tree_digest.hexdigest(),
        "imported_source_files": len(sources),
        "measurement_script_sha256": sha256(script.read_bytes()).hexdigest(),
        "python": platform.python_version(),
        "qt": qVersion(),
        "logical_cpus": os.cpu_count(),
        "physical_ram_bytes": psutil.virtual_memory().total,
    }
