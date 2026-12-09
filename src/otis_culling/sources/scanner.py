"""CM03: read-only, reparse-safe scan of independent JPG/RAW roots."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
from typing import Callable, Protocol

from PIL import Image

from ..domain.contracts import (
    PhotoAsset, PhotoReadStatus, RootInspection, ScanReport,
    SourceFingerprint, SourceMode, SourceRoots,
)
from ..domain.ids import compute_asset_id
from .exif import inspect_jpeg
from .pairing import RawPairer
from .raw_decoder import RAW_EXTENSIONS

JPG = frozenset({".jpg", ".jpeg"})
OTHER = frozenset({".png", ".webp", ".bmp", ".tif", ".tiff"})
XMP = frozenset({".xmp"})
SUPPORTED = JPG | RAW_EXTENSIONS | OTHER | XMP
FILE_ATTRIBUTE_REPARSE_POINT = 0x400


@dataclass(frozen=True)
class ScanOptions:
    recursive: bool = True
    follow_reparse_points: bool = False
    extensions: tuple[str, ...] = tuple(sorted(SUPPORTED))
    exact_case_ids: bool = False


class CancelToken(Protocol):
    def is_cancelled(self) -> bool: ...


def _reparse(entry: os.DirEntry[str]) -> bool:
    if entry.is_symlink():
        return True
    status = entry.stat(follow_symlinks=False)
    return bool(getattr(status, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def _entries(folder, diagnostics, *, retry):
    for attempt in range(2 if retry else 1):
        try:
            with os.scandir(folder) as entries:
                yield from entries
            return
        except OSError as exc:
            if not retry or attempt:
                diagnostics.append("SOURCE_SCAN_IO:" + type(exc).__name__)
            else:
                diagnostics.append("SOURCE_SCAN_RETRY:" + type(exc).__name__)


class SourceScanner:
    def inspect_root(self, root, options: ScanOptions | None = None) -> RootInspection:
        settings = options or ScanOptions()
        report = self.scan(
            SourceRoots(jpg_root=root if root.kind == "JPG" else None,
                        raw_root=root if root.kind == "RAW" else None),
            settings,
        )
        return RootInspection(
            root=root, supported_files=len(report.assets),
            unsupported_files=sum("UNREADABLE" in message for message in report.diagnostics),
            warnings=report.diagnostics,
        )

    def scan(
        self,
        roots: SourceRoots,
        options: ScanOptions,
        cancel: CancelToken | None = None,
        *,
        on_batch: Callable[[tuple[PhotoAsset, ...]], None] | None = None,
        batch_size: int = 8,
    ) -> ScanReport:
        if batch_size < 1:
            raise ValueError("INVALID_SCAN_BATCH")
        batch = []
        first_batch = True
        source_roots = [root for root in (roots.jpg_root, roots.raw_root) if root]
        if not source_roots:
            raise ValueError("NO_SOURCE_ROOT")
        if len({root.root_id for root in source_roots}) != len(source_roots):
            raise ValueError("DUPLICATE_ROOT_ID")
        mode = SourceMode(roots.mode)
        physical: list[PhotoAsset] = []
        seen_physical: set[str] = set()
        diagnostics: list[str] = []
        root_rel_casefold: dict[tuple[str, str], str] = {}
        accepted_extensions = {e.casefold() for e in options.extensions}
        bases = set()
        for root in source_roots:
            if root.kind not in ("JPG", "RAW"):
                raise ValueError("INVALID_ROOT_KIND")
            source_path = Path(root.path)
            if source_path.is_symlink() or (
                hasattr(source_path, "is_junction") and source_path.is_junction()
            ):
                raise ValueError("UNSAFE_ROOT_REPARSE_POINT")
            base = source_path.resolve(strict=True)
            if not base.is_dir():
                raise ValueError("SOURCE_NOT_DIRECTORY")
            if str(base) in bases:
                continue
            bases.add(str(base))
            folders = [base]
            scheduled = {str(base)}
            while folders:
                if cancel is not None and cancel.is_cancelled():
                    diagnostics.append("SCAN_CANCELLED")
                    break
                folder = folders.pop()
                for entry in _entries(folder, diagnostics, retry=options.exact_case_ids):
                    if cancel is not None and cancel.is_cancelled():
                        diagnostics.append("SCAN_CANCELLED")
                        break
                    item = Path(entry.path)
                    try:
                        if _reparse(entry):
                            diagnostics.append("REPARSE_POINT_SKIPPED:" + item.name)
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if options.recursive and root.scan_recursively and str(item) not in scheduled:
                                scheduled.add(str(item))
                                folders.append(item)
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        if item.suffix.casefold() not in accepted_extensions:
                            continue
                        canonical = item.resolve(strict=True)
                        if not canonical.is_relative_to(base):
                            diagnostics.append("PATH_ESCAPES_ROOT:" + item.name)
                            continue
                        # Distinct case-sensitive Windows NTFS entries must not
                        # be silently deduplicated by casefold. Record a collision
                        # and retain separate physical records for safe review.
                        physical_path = str(canonical)
                        if physical_path in seen_physical:
                            continue
                        seen_physical.add(physical_path)
                        relative = item.relative_to(base).as_posix()
                        collision_key = (root.root_id, relative.casefold())
                        prior = root_rel_casefold.get(collision_key)
                        case_collision = prior is not None and prior != relative
                        if case_collision:
                            diagnostics.append("CASEFOLD_COLLISION:" + relative)
                        root_rel_casefold[collision_key] = relative
                        suffix = item.suffix.casefold()
                        role = (
                            "JPG" if suffix in JPG else
                            "RAW" if suffix in RAW_EXTENSIONS else
                            "XMP" if suffix in XMP else "OTHER"
                        )
                        stat = entry.stat(follow_symlinks=False)
                        width = height = orientation = None
                        captured = datetime.fromtimestamp(stat.st_mtime, timezone.utc)
                        confidence = "FALLBACK_MTIME"
                        clock = None
                        read_status = PhotoReadStatus.OK
                        if role in ("JPG", "OTHER"):
                            try:
                                observations = inspect_jpeg(item, stat.st_mtime)
                                width, height, orientation = (
                                    observations.width,
                                    observations.height,
                                    observations.orientation,
                                )
                                captured = observations.captured_at_utc
                                confidence = observations.timestamp_confidence
                                clock = observations.capture_clock
                            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                                read_status = PhotoReadStatus.UNREADABLE
                                diagnostics.append("IMAGE_UNREADABLE:" + relative)
                        identity = compute_asset_id(root.root_id, relative, role)
                        if options.exact_case_ids:
                            identity = sha256((root.root_id + "|" + relative + "|" + role).encode("utf-8")).hexdigest()
                        physical.append(
                            PhotoAsset(
                                asset_id=identity, root_id=root.root_id,
                                source_path=canonical, relative_path=relative,
                                media_type=role,
                                fingerprint=SourceFingerprint(
                                    size_bytes=stat.st_size, mtime_ns=stat.st_mtime_ns
                                ),
                                width=width, height=height,
                                exif_orientation=orientation,
                                captured_at_utc=captured,
                                timestamp_confidence=confidence,
                                read_status=read_status, capture_clock=clock,
                            )
                        )
                        if on_batch:
                            batch.append(physical[-1])
                            if first_batch or len(batch) >= batch_size:
                                on_batch(tuple(batch))
                                batch.clear()
                                first_batch = False
                    except OSError as exc:
                        diagnostics.append("SOURCE_ENTRY_IO:" + type(exc).__name__)
                if cancel is not None and cancel.is_cancelled():
                    break
        if on_batch and batch and not (cancel and cancel.is_cancelled()):
            on_batch(tuple(batch))
        # Keep the historical folded ID for the lexically first conflicting path.
        # Do this after enumeration so filesystem iteration order cannot change IDs.
        if not options.exact_case_ids:
            used = set()
            unique = []
            for asset in sorted(physical, key=lambda a: (a.root_id, a.relative_path.casefold(), a.relative_path)):
                if asset.asset_id in used:
                    key = asset.root_id + "|case-conflict|" + asset.relative_path + "|" + asset.media_type
                    asset = replace(asset, asset_id=sha256(key.encode("utf-8")).hexdigest())
                used.add(asset.asset_id)
                unique.append(asset)
            physical = unique
        return pair_physical(physical, mode, diagnostics)


def pair_physical(physical, mode, diagnostics=()):
    paired = RawPairer().pair(physical, mode=mode)
    by_id = {asset.asset_id: asset for asset in physical}
    selected = tuple(
        replace(by_id[family.primary_asset_id], family_id=family.family_id)
        for family in paired.families
        if family.primary_asset_id in by_id
    )
    return ScanReport(
        assets=selected, pairing=paired, diagnostics=tuple(diagnostics)
    )
