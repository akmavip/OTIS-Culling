"""Stable source-scoped logical photo IDs for Windows-safe paths."""
from __future__ import annotations
from hashlib import sha256
from pathlib import PurePosixPath


def compute_asset_id(root_id: str, relative_path: str, role: str) -> str:
    rel = str(relative_path).replace("\\", "/")
    path = PurePosixPath(rel)
    if (
        not rel or rel.startswith(("/", "\\")) or ":" in rel
        or path.is_absolute() or any(p in ("", ".", "..") for p in rel.split("/"))
        or not root_id or not role or ".." in path.parts
    ):
        raise ValueError("UNSAFE_RELATIVE_PATH")
    key = root_id.casefold() + "|" + rel.casefold() + "|" + role.upper()
    return sha256(key.encode("utf-8")).hexdigest()
