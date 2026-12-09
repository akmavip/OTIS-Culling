"""First-open SQLite snapshot for v3. Older executables keep their own catalog."""
from contextlib import closing
import os
import shutil
from pathlib import Path
import sqlite3
import tempfile


def _publish_new(temporary: Path, destination: Path):
    try:
        if os.name == "nt":
            os.rename(temporary, destination)
        else:
            os.link(temporary, destination)
    except FileExistsError:
        pass


def manual_mirror_for_workflow(directory: Path, version: int) -> Path:
    """Seed a versioned JSON mirror once, without writing to an older install."""
    old = directory / "manual_overrides.json"
    if version == 2:
        return old
    if version != 3:
        raise ValueError("Unsupported culling workflow")
    dest = directory / "manual_overrides-v3.json"
    if dest.exists():
        return dest
    fd, name = tempfile.mkstemp(dir=directory, prefix=".manual-v3-", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as output:
            try:
                with old.open("rb") as original:
                    shutil.copyfileobj(original, output)
            except FileNotFoundError:
                output.write(b"{}")
        _publish_new(temporary, dest)
        return dest
    finally:
        temporary.unlink(missing_ok=True)


def catalog_for_workflow(directory: Path, version: int) -> Path:
    old = directory / "sessions.db"
    if version == 2:
        return old
    if version != 3:
        raise ValueError("Unsupported culling workflow")
    dest = directory / "sessions-v3.db"
    if dest.exists():
        return dest
    fd, name = tempfile.mkstemp(dir=directory, prefix=".sessions-v3-", suffix=".db")
    os.close(fd)
    temporary = Path(name)
    try:
        if old.is_file():
            # The backup API includes committed WAL pages while a v2 window is open.
            with closing(sqlite3.connect(old.resolve().as_uri() + "?mode=ro", uri=True)) as source:
                with closing(sqlite3.connect(temporary)) as target:
                    source.backup(target)
                    target.execute("PRAGMA journal_mode=DELETE")
        _publish_new(temporary, dest)
    finally:
        temporary.unlink(missing_ok=True)
    return dest
