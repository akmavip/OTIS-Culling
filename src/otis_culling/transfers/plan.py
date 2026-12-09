"""CM15 immutable copy plan: full physical members and SHA-256 evidence."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .preflight import (
    TransferPreflightError, validate_destinations,
    validate_capacity, validate_member, validate_roots
)


# Older transaction manifests stored only the first three values.
DecisionSnapshot = tuple[str, int, str | None] | tuple[str, int, str | None, bool]


@dataclass(frozen=True)
class PlannedMember:
    source_path: Path
    destination_path: Path
    relative_path: str
    size_bytes: int
    mtime_ns: int
    sha256_hex: str
    file_id: tuple[int, int] | None = None


@dataclass(frozen=True)
class TransferPlan:
    tx_id: str
    source_root: Path
    dest_root: Path
    members: tuple[PlannedMember,...]
    mode: str = "COPY"
    restore_subset: bool = False
    run_id: str | None = None
    decisions: tuple[DecisionSnapshot, ...] = ()


def file_sha256(path: Path) -> str:
    digest=sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda:file.read(1024*1024),b""):
            digest.update(chunk)
    return digest.hexdigest()


COMPANION_EXTENSIONS = {".jpg", ".jpeg", ".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf", ".xmp"}


def validate_family(plan: TransferPlan):
    by_directory = {}
    for member in plan.members:
        if member.destination_path != plan.dest_root / member.relative_path:
            raise TransferPreflightError("DESTINATION_PATH_CHANGED")
        by_directory.setdefault(member.source_path.parent, set()).add(member.source_path)
        current = member.source_path.stat()
        if member.file_id is not None and member.file_id != (current.st_dev, current.st_ino):
            raise TransferPreflightError("SOURCE_FILE_REPLACED")
    for directory, planned in by_directory.items():
        stems = {item.stem.casefold() for item in planned}
        for sibling in directory.iterdir():
            if (sibling.stem.casefold() in stems and sibling.suffix.casefold() in COMPANION_EXTENSIONS
                    and sibling not in planned):
                raise TransferPreflightError("FAMILY_CHANGED_SINCE_PREVIEW")


def prepare_copy_plan(source_root: Path, destination: Path,
                      selected_relative_members: list[str]) -> TransferPlan:
    source,dest=validate_roots(source_root,destination)
    if not selected_relative_members:
        raise TransferPreflightError("EMPTY_TRANSFER_SELECTION")
    # Include the entire on-disk JPG/RAW/XMP family even if caller selected
    # only one visible card. Conservatively pair only same directory+stem.
    expanded={}
    for requested in selected_relative_members:
        selected=validate_member(source,requested)
        for item in selected.parent.iterdir():
            if (item.suffix.casefold() in COMPANION_EXTENSIONS and
                item.stem.casefold()==selected.stem.casefold()):
                relative=item.relative_to(source).as_posix()
                validate_member(source,relative)
                expanded[relative]=True
        relative=selected.relative_to(source).as_posix()
        expanded[relative]=True
    relatives=sorted(expanded,key=lambda x:(x.casefold(),x))
    validate_destinations(dest,relatives)
    members=[]
    for relative in relatives:
        path=validate_member(source,relative)
        before=path.stat()
        digest=file_sha256(path)
        after=path.stat()
        if (before.st_size,before.st_mtime_ns,before.st_dev,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_dev,after.st_ino):
            raise TransferPreflightError("SOURCE_CHANGED_DURING_PREFLIGHT")
        members.append(PlannedMember(
            source_path=path,destination_path=dest/relative,
            relative_path=relative,size_bytes=before.st_size,
            mtime_ns=before.st_mtime_ns,sha256_hex=digest,file_id=(before.st_dev,before.st_ino),
        ))
    validate_capacity(dest, sum(member.size_bytes for member in members))
    return TransferPlan(str(uuid4()),source,dest,tuple(members))
