"""Bounded guess of a folder's photo kind for the source-mode picker (v11.18 PD-14); no Qt."""
import os
from pathlib import Path

from ..analysis import JPG_EXTENSIONS, RAW_EXTENSIONS


def detect_source_kind(folder, *, recursive=True, limit=20000):
    """Return "RAW_ONLY" (RAW files, no JPG), "JPG" (any JPG) or None (unknown).

    Read-only directory listing; stops at the first JPG or after ``limit`` entries.
    Network paths, hidden folders and links are skipped. Unknown never changes the mode.
    """
    root = str(folder)
    if root.startswith(("\\\\", "//")):
        return None
    pending, seen, raw = [root], 0, False
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    seen += 1
                    if seen > limit:
                        return None
                    name = entry.name
                    if name.startswith("."):
                        continue
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir():
                            if recursive:
                                pending.append(entry.path)
                            continue
                    except OSError:
                        continue
                    suffix = Path(name).suffix.lower()
                    if suffix in JPG_EXTENSIONS:
                        return "JPG"
                    raw = raw or suffix in RAW_EXTENSIONS
        except OSError:
            return None
    return "RAW_ONLY" if raw else None
