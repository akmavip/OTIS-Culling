"""CM15: secure no-write transfer preflight."""
from __future__ import annotations

from pathlib import Path
import os
import shutil
import stat


class TransferPreflightError(ValueError):
    pass


def _reject_reparse(path: Path):
    for component in (path, *path.parents):
        try:
            metadata = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(metadata.st_mode) or (
            getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise TransferPreflightError("REPARSE_POINT_UNSAFE")


def _reject_windows_filename(name: str):
    if not name or name.strip(" .") != name:
        raise TransferPreflightError("INVALID_WINDOWS_FILENAME")
    if any(ord(c) < 32 for c in name) or any(x in name for x in '<>:"|?*'):
        raise TransferPreflightError("INVALID_WINDOWS_FILENAME")
    if name.split(".")[0].upper() in {
        "CON","PRN","AUX","NUL",
        *(f"COM{i}" for i in range(1,10)),
        *(f"LPT{i}" for i in range(1,10)),
    }:
        raise TransferPreflightError("WINDOWS_RESERVED_NAME")


def validate_roots(source_root: Path, destination: Path) -> tuple[Path, Path]:
    source=Path(source_root)
    dest=Path(destination)
    _reject_reparse(source)
    _reject_reparse(dest)
    try:
        source=source.resolve(strict=True)
    except OSError as exc:
        raise TransferPreflightError("SOURCE_ROOT_MISSING") from exc
    if not source.is_dir():
        raise TransferPreflightError("SOURCE_NOT_DIRECTORY")
    dest=dest.resolve(strict=False)
    if dest==source or dest.is_relative_to(source):
        raise TransferPreflightError("DESTINATION_INSIDE_SOURCE")
    if source.is_relative_to(dest):
        raise TransferPreflightError("SOURCE_INSIDE_DESTINATION")
    for part in dest.parts:
        if part in (dest.anchor,"\\","/"):
            continue
        _reject_windows_filename(part)
    return source,dest


def validate_member(source_root: Path, relative: str) -> Path:
    selected=Path(relative)
    if selected.anchor or ".." in selected.parts or not selected.parts:
        raise TransferPreflightError("INVALID_RELATIVE_PATH")
    for piece in selected.parts:
        _reject_windows_filename(piece)
    source=source_root/selected
    _reject_reparse(source)
    try:
        resolved=source.resolve(strict=True)
    except OSError as exc:
        raise TransferPreflightError("SOURCE_MISSING") from exc
    if not resolved.is_relative_to(source_root) or not resolved.is_file():
        raise TransferPreflightError("SOURCE_UNSAFE")
    for parent in resolved.parents:
        if parent==source_root:
            break
        _reject_reparse(parent)
    return resolved


def validate_destinations(destination: Path, relative_paths: list[str]):
    known=set()
    parents = set()
    for item in relative_paths:
        target=destination/item
        _reject_reparse(target)
        if target.parent not in parents:
            validate_capacity(target.parent, 0)
            parents.add(target.parent)
        if target.exists() or target.is_symlink():
            raise TransferPreflightError("DESTINATION_EXISTS")
        key=item.casefold()
        if key in known:
            raise TransferPreflightError("CASEFOLD_DESTINATION_COLLISION")
        known.add(key)
        if target.parent.exists():
            for previous in target.parent.iterdir():
                if previous.name.casefold()==target.name.casefold():
                    raise TransferPreflightError("DESTINATION_EXISTS")

def existing_parent(destination: Path) -> Path:
    ancestor = destination
    while not ancestor.exists() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    return ancestor


def validate_capacity(destination: Path, size_bytes: int):
    ancestor = existing_parent(destination)
    if not ancestor.is_dir() or not os.access(ancestor, os.W_OK):
        raise TransferPreflightError("DESTINATION_NOT_WRITABLE")
    if os.name == "nt":
        from .windows_locks import check_directory_writable
        check_directory_writable(ancestor, new_directory=ancestor != destination)
    if shutil.disk_usage(ancestor).free < size_bytes:
        raise TransferPreflightError("INSUFFICIENT_DISK_SPACE")
