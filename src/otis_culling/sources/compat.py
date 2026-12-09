"""Temporary adapter from CM03 source-scanner DTOs to existing engine assets.

Retained until CM05/CM09 complete the typed domain migration. The same
adapted list MUST feed preview and inference so logical photo identity stays
stable and RAW/XMP companions are not dropped.
"""
from __future__ import annotations

from ..core import PhotoAsset as LegacyPhotoAsset
from ..domain.contracts import ScanReport, SourceRoots, PhotoReadStatus
from .exif import upright_size


def to_legacy_assets(
    report: ScanReport, roots: SourceRoots
) -> list[LegacyPhotoAsset]:
    root_paths = {
        root.root_id: root.path
        for root in (roots.jpg_root, roots.raw_root)
        if root is not None
    }
    family_by_primary = {
        family.primary_asset_id: family
        for family in report.pairing.families
    }
    converted: list[LegacyPhotoAsset] = []
    for logical in report.assets:
        family = family_by_primary[logical.asset_id]
        width, height = upright_size(logical.width or 0, logical.height or 0, logical.exif_orientation)
        member_paths = tuple(
            path for path in family.member_paths if path != logical.source_path
        )
        converted.append(
            LegacyPhotoAsset(
                asset_id=logical.asset_id,
                path=logical.source_path,
                root=root_paths[logical.root_id],
                relative_path=logical.relative_path,
                width=width,
                height=height,
                source_dimensions_known=width > 0 and height > 0,
                captured_at=(
                    logical.captured_at_utc.timestamp()
                    if logical.captured_at_utc is not None else 0.0
                ),
                timestamp_confidence=logical.timestamp_confidence,
                capture_clock=logical.capture_clock,
                is_readable=logical.read_status == PhotoReadStatus.OK,
                media_type=logical.media_type,
                companions=member_paths,
                pair_conflict=family.status == "PAIR_CONFLICT",
            )
        )
    return converted
