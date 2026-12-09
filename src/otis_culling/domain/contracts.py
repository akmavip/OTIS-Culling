"""Canonical domain subset used by the persistent culling repository."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Mapping


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SourceMode(StrEnum):
    JPG_PLUS_RAW = "JPG_PLUS_RAW"
    RAW_ONLY = "RAW_ONLY"


class TransferMode(StrEnum):
    COPY = "COPY"
    MOVE = "MOVE"


class CollisionPolicy(StrEnum):
    SKIP = "SKIP"
    RENAME_NEW = "RENAME_NEW"


class DecisionValue(StrEnum):
    KEEP = "KEEP"
    REJECT = "REJECT"
    PENDING = "PENDING"


class DecisionOrigin(StrEnum):
    AUTO = "AUTO"
    USER = "USER"
    UNDECIDED = "UNDECIDED"


class RunState(StrEnum):
    CREATED = "CREATED"
    SOURCE_PREVIEW_READY = "SOURCE_PREVIEW_READY"
    SCANNING = "SCANNING"
    ANALYZING = "ANALYZING"
    GROUPING = "GROUPING"
    READY_FOR_REVIEW = "READY_FOR_REVIEW"
    PAUSED = "PAUSED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    COMPLETED = "COMPLETED"


@dataclass(frozen=True)
class SourceRoot:
    root_id: str
    path: Path
    kind: str  # "JPG" or "RAW"
    scan_recursively: bool = True


@dataclass(frozen=True)
class SourceRoots:
    jpg_root: SourceRoot | None = None
    raw_root: SourceRoot | None = None
    mode: SourceMode = SourceMode.JPG_PLUS_RAW


@dataclass(frozen=True)
class CullingRun:
    run_id: str
    project_id: str
    generation: int
    state: RunState
    roots: SourceRoots
    settings_json: str
    revision: int
    created_at_utc: datetime
    updated_at_utc: datetime


@dataclass(frozen=True)
class DecisionRecord:
    run_id: str
    asset_id: str
    auto_decision: DecisionValue = DecisionValue.PENDING
    manual_override: DecisionValue | None = None
    issues: frozenset[str] = frozenset()
    reason_codes: tuple[str, ...] = ()
    origin: DecisionOrigin = DecisionOrigin.UNDECIDED
    revision: int = 0
    updated_at_utc: datetime = field(default_factory=utc_now)

    @property
    def effective_decision(self) -> DecisionValue:
        return self.manual_override or self.auto_decision


@dataclass(frozen=True)
class DecisionSnapshot:
    run_id: str
    revision: int
    decisions: tuple[DecisionRecord, ...]
    keep_count: int
    reject_count: int
    pending_count: int
    issue_counts: Mapping[str, int]


@dataclass(frozen=True)
class MigrationReport:
    imported: int
    skipped: int
    errors: tuple[str, ...] = ()


class PhotoReadStatus(StrEnum):
    OK = "OK"
    UNREADABLE = "UNREADABLE"
    UNSUPPORTED = "UNSUPPORTED"
    MISSING_SOURCE = "MISSING_SOURCE"
    PAIR_CONFLICT = "PAIR_CONFLICT"


@dataclass(frozen=True)
class SourceFingerprint:
    size_bytes: int
    mtime_ns: int
    quick_sha256: str | None = None
    full_sha256: str | None = None


@dataclass(frozen=True)
class PhotoAsset:
    asset_id: str
    root_id: str
    source_path: Path
    relative_path: str
    media_type: str
    fingerprint: SourceFingerprint
    width: int | None = None
    height: int | None = None
    exif_orientation: int | None = None
    captured_at_utc: datetime | None = None
    timestamp_confidence: str = "UNKNOWN"
    family_id: str | None = None
    read_status: PhotoReadStatus = PhotoReadStatus.OK
    capture_clock: dict | None = None


@dataclass(frozen=True)
class AssetFamily:
    family_id: str
    primary_asset_id: str
    member_paths: tuple[Path, ...]
    status: str = "SINGLE"
    reason: str | None = None


@dataclass(frozen=True)
class PairingReport:
    families: tuple[AssetFamily, ...]
    conflicts: tuple[str, ...] = ()
    orphan_jpg_ids: tuple[str, ...] = ()
    orphan_raw_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScanReport:
    assets: tuple[PhotoAsset, ...]
    pairing: PairingReport
    diagnostics: tuple[str, ...] = ()


@dataclass(frozen=True)
class Diagnostic:
    code: str
    message_vi: str
    severity: str = "WARN"
    asset_id: str | None = None
    retryable: bool = False


@dataclass(frozen=True)
class RGBImage:
    asset_id: str
    width: int
    height: int
    rgb24_bytes: bytes
    orientation_applied: bool = True


@dataclass(frozen=True)
class RootInspection:
    root: SourceRoot
    supported_files: int
    unsupported_files: int
    warnings: tuple[str, ...] = ()
