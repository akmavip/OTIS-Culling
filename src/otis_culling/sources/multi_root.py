"""Read-only organization plans for saved multi-root photo sessions."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, TYPE_CHECKING

from ..domain.contracts import SourceFingerprint, SourceRoot
from ..transfers.preflight import validate_member
from .fingerprints import capture_source_fingerprints, FingerprintCancelled
from .raw_decoder import RAW_EXTENSIONS

if TYPE_CHECKING:
    from ..engine import PhotoAnalysis
    from ..storage.session_catalog import SessionEntry


class OrganizationMode(StrEnum):
    MERGE = "MERGE"
    SPLIT_SESSIONS = "SPLIT_SESSIONS"
    SPLIT_MEDIA = "SPLIT_MEDIA"


@dataclass(frozen=True)
class FamilyMember:
    root_id: str
    relative_path: str
    media_type: str
    expected: SourceFingerprint | None


@dataclass(frozen=True)
class SavedFamily:
    family_id: str
    asset_id: str
    decision_revision: int
    members: tuple[FamilyMember, ...]


@dataclass(frozen=True)
class OrganizationSession:
    run_id: str
    roots: tuple[SourceRoot, ...]
    families: tuple[SavedFamily, ...]

    @classmethod
    def from_saved_run(cls, entry: SessionEntry, records: Iterable[PhotoAnalysis]) -> OrganizationSession:
        # The catalog records JPG/RAW roles per run. Namespace these roles by
        # run ID so cross-root families and relinked sessions retain identity.
        roots = tuple(
            SourceRoot(f"{entry.run_id}:{role}", path, role)
            for role, path in (("JPG", entry.source_root), ("RAW", entry.raw_root))
            if path is not None
        )
        families = []
        for record in records:
            asset = record.asset
            members = []
            for path in (asset.path, *asset.companions):
                root = next((root for root in roots if path.is_relative_to(root.path)), None)
                if root is None:
                    raise ValueError("SESSION_MEMBER_OUTSIDE_SOURCE_ROOT")
                saved = record.source_fingerprints.get(str(path))
                expected = None if saved is None else _fingerprint(saved)
                members.append(FamilyMember(
                    root.root_id, path.relative_to(root.path).as_posix(), _media_type(path), expected
                ))
            family_id = sha256(f"{entry.run_id}\0{asset.asset_id}".encode("utf-8")).hexdigest()
            families.append(SavedFamily(family_id, asset.asset_id, record.decision.revision, tuple(members)))
        return cls(entry.run_id, roots, tuple(families))


@dataclass(frozen=True)
class PlannedMember:
    run_id: str
    root_id: str
    asset_id: str
    family_id: str
    decision_revision: int
    source_path: Path
    source_relative: str
    destination_relative: str
    media_type: str
    fingerprint: SourceFingerprint | None

    @property
    def sha256(self) -> str | None:
        return self.fingerprint.full_sha256 if self.fingerprint else None


@dataclass(frozen=True)
class OrganizationIssue:
    code: str
    detail: str
    blocking: bool


@dataclass(frozen=True)
class MergePlan:
    mode: OrganizationMode
    run_ids: tuple[str, ...]
    roots: tuple[SourceRoot, ...]
    members: tuple[PlannedMember, ...]
    issues: tuple[OrganizationIssue, ...]

    @property
    def blocked(self) -> bool:
        return any(issue.blocking for issue in self.issues)


def _fingerprint(value) -> SourceFingerprint:
    return SourceFingerprint(value["size_bytes"], value["mtime_ns"], full_sha256=value["sha256"])


def _media_type(path: Path) -> str:
    extension = path.suffix.casefold()
    if extension in RAW_EXTENSIONS:
        return "RAW"
    if extension in (".jpg", ".jpeg"):
        return "JPG"
    return "XMP" if extension == ".xmp" else "OTHER"


def _media_folder(member: FamilyMember, family: SavedFamily) -> str:
    if member.media_type != "XMP":
        return member.media_type
    sidecar = PurePosixPath(member.relative_path).with_suffix("").as_posix().casefold()
    for companion in family.members:
        if companion.root_id != member.root_id or companion.media_type not in ("RAW", "JPG"):
            continue
        stem = PurePosixPath(companion.relative_path).with_suffix("").as_posix().casefold()
        if stem == sidecar:
            return companion.media_type
    return family.members[0].media_type


class MultiRootService:
    """Preflight logical session views without publishing a destination or touching sources."""

    def prepare_merge_split(
        self, roots: Iterable[OrganizationSession], *,
        mode: OrganizationMode = OrganizationMode.MERGE,
        should_cancel: Callable[[], bool] | None = None,
    ) -> MergePlan:
        mode = OrganizationMode(mode)
        sessions = tuple(sorted(roots, key=lambda session: session.run_id))
        run_ids = tuple(session.run_id for session in sessions)
        if len(set(run_ids)) != len(run_ids):
            raise ValueError("DUPLICATE_SESSION")
        if not sessions:
            raise ValueError("NO_SAVED_SESSIONS")
        if mode == OrganizationMode.MERGE and len(sessions) < 2:
            raise ValueError("MERGE_REQUIRES_TWO_SESSIONS")

        all_roots = tuple(root for session in sessions for root in session.roots)
        if len({root.root_id for root in all_roots}) != len(all_roots):
            raise ValueError("DUPLICATE_ROOT_ID")
        issues = []
        members = []
        checked = {}
        for number, session in enumerate(sessions, 1):
            root_by_id = {root.root_id: root for root in session.roots}
            if not session.families:
                issues.append(OrganizationIssue("EMPTY_SESSION", session.run_id, True))
            families = sorted(session.families, key=lambda family: family.asset_id)
            if len({family.asset_id for family in families}) != len(families):
                raise ValueError("DUPLICATE_ASSET_ID")
            for family in families:
                for member in family.members:
                    if should_cancel is not None and should_cancel():
                        raise FingerprintCancelled()
                    root = root_by_id.get(member.root_id)
                    if root is None:
                        raise ValueError("SESSION_MEMBER_OUTSIDE_SOURCE_ROOT")
                    relative = member.relative_path.replace("\\", "/")
                    location = root.path / relative
                    actual = None
                    try:
                        path = validate_member(root.path, relative)
                        fingerprint = checked.get(str(path))
                        if fingerprint is None:
                            result = capture_source_fingerprints((path,), should_cancel)
                            fingerprint = _fingerprint(result[str(path)])
                            checked[str(path)] = fingerprint
                        actual = fingerprint
                        if member.expected is not None and actual != member.expected:
                            issues.append(OrganizationIssue("SOURCE_CHANGED", str(location), True))
                    except (OSError, ValueError) as exc:
                        issues.append(OrganizationIssue("SOURCE_UNAVAILABLE", f"{location} · {exc}", True))

                    if mode == OrganizationMode.MERGE:
                        folder = "Gom chung"
                    elif mode == OrganizationMode.SPLIT_SESSIONS:
                        folder = f"Phiên-{number:02d}"
                    else:
                        folder = _media_folder(member, family)
                    members.append(PlannedMember(
                        session.run_id, root.root_id, family.asset_id, family.family_id,
                        family.decision_revision, location, relative, f"{folder}/{relative}",
                        member.media_type, actual,
                    ))

        self._find_conflicts(members, issues)
        return MergePlan(mode, run_ids, all_roots, tuple(members), tuple(issues))

    @staticmethod
    def _find_conflicts(members, issues):
        destinations = defaultdict(list)
        by_hash = defaultdict(list)
        by_source = defaultdict(list)
        for member in members:
            destinations[member.destination_relative.casefold()].append(member)
            by_source[str(member.source_path)].append(member)
            if member.sha256:
                by_hash[member.sha256].append(member)

        for key, group in destinations.items():
            relative = group[0].destination_relative
            if len(group) > 1:
                locations = ", ".join(f"{member.run_id} · {member.source_path}" for member in group)
                issues.append(OrganizationIssue("DESTINATION_COLLISION", f"{relative}: {locations}", True))
            for parent in PurePosixPath(key).parents:
                if parent.as_posix() in destinations:
                    original = destinations[parent.as_posix()][0].destination_relative
                    issues.append(OrganizationIssue("DESTINATION_FILE_FOLDER_COLLISION", f"{original} / {relative}", True))

        for path, group in by_source.items():
            if len(group) > 1:
                issues.append(OrganizationIssue("REPEATED_SOURCE_FILE", path, False))
        for group in by_hash.values():
            paths = sorted({str(member.source_path) for member in group})
            if len(paths) > 1:
                issues.append(OrganizationIssue("DUPLICATE_CONTENT", ", ".join(paths), False))
