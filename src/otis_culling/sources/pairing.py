"""Conservative root-relative pairing of JPG/RAW/XMP without source writes."""
from __future__ import annotations
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from typing import Sequence

from ..domain.contracts import AssetFamily, PairingReport, PhotoAsset, SourceMode


def _family_id(primary_id: str) -> str:
    return sha256(("family|" + primary_id).encode("utf-8")).hexdigest()


def _member_family(primary: PhotoAsset, members: Sequence[PhotoAsset], status: str) -> AssetFamily:
    by_path = {str(x.source_path): x.source_path for x in members}
    paths = tuple(by_path[k] for k in sorted(by_path, key=lambda p: (p.casefold(), p)))
    return AssetFamily(
        family_id=_family_id(primary.asset_id),
        primary_asset_id=primary.asset_id,
        member_paths=paths,
        status=status,
    )


class RawPairer:
    """Do not link two event folders just because DSC0001 has the same name."""

    def pair(
        self,
        physical_assets: Sequence[PhotoAsset],
        *,
        mode: SourceMode | str = SourceMode.JPG_PLUS_RAW,
    ) -> PairingReport:
        normalized_mode = SourceMode(mode)
        by_name: dict[tuple[str, str], list[PhotoAsset]] = defaultdict(list)
        for item in physical_assets:
            relative = Path(item.relative_path)
            key = (relative.parent.as_posix().casefold(), relative.stem.casefold())
            by_name[key].append(item)
        families: list[AssetFamily] = []
        conflicts: list[str] = []
        orphans_jpg: list[str] = []
        orphans_raw: list[str] = []
        for key in sorted(by_name):
            entries = sorted(by_name[key], key=lambda x: str(x.source_path).casefold())
            jpg = [x for x in entries if x.media_type == "JPG"]
            raw = [x for x in entries if x.media_type == "RAW"]
            xmp = [x for x in entries if x.media_type == "XMP"]
            other = [x for x in entries if x.media_type == "OTHER"]
            if len(jpg) > 1 or len(raw) > 1:
                conflicts.append("PAIR_DUPLICATE_STEM:" + "/".join(key))
                # Multiple physical primaries with equivalent Windows names
                # must not be collapsed or published to the same destination.
                chosen = raw if normalized_mode == SourceMode.RAW_ONLY else jpg + raw + other
                for primary in chosen:
                    families.append(_member_family(primary, (primary,), "PAIR_CONFLICT"))
                continue
            has_both = bool(jpg and raw)
            separate_roots = has_both and jpg[0].root_id != raw[0].root_id
            time_conflict = False
            if separate_roots:
                left, right = jpg[0], raw[0]
                if left.captured_at_utc is not None and right.captured_at_utc is not None:
                    # Fallback mtime is weak evidence; a huge mismatch is a
                    # strong reason to avoid assuming a cross-root pairing.
                    both_fallback = (
                        left.timestamp_confidence == "FALLBACK_MTIME"
                        and right.timestamp_confidence == "FALLBACK_MTIME"
                    )
                    both_exif = (
                        left.timestamp_confidence == "EXIF"
                        and right.timestamp_confidence == "EXIF"
                    )
                    if (both_fallback or both_exif) and abs(
                        (left.captured_at_utc-right.captured_at_utc).total_seconds()
                    ) > 300:
                        time_conflict = True
            if time_conflict:
                conflicts.append("PAIR_TIME_CONFLICT:" + "/".join(key))
                for primary in (jpg + raw):
                    companion = [primary] + [x for x in xmp if x.root_id == primary.root_id]
                    if normalized_mode != SourceMode.RAW_ONLY or primary.media_type == "RAW":
                        families.append(_member_family(primary, companion, "PAIR_CONFLICT"))
                continue

            if normalized_mode == SourceMode.RAW_ONLY:
                if raw:
                    primary = raw[0]
                    families.append(_member_family(primary, entries, "PAIRED" if has_both else "SINGLE"))
                else:
                    orphans_jpg.extend(x.asset_id for x in jpg)
            elif jpg:
                primary = jpg[0]
                members = jpg + raw + xmp
                families.append(_member_family(primary, members, "PAIRED" if has_both else "SINGLE"))
            elif raw:
                primary = raw[0]
                families.append(_member_family(primary, raw + xmp, "SINGLE"))
                orphans_raw.append(primary.asset_id)
            for single in other:
                if normalized_mode != SourceMode.RAW_ONLY:
                    families.append(_member_family(single, (single,), "SINGLE"))
            if xmp and not jpg and not raw:
                conflicts.append("ORPHAN_XMP:" + "/".join(key))
        families.sort(key=lambda x: x.primary_asset_id)
        return PairingReport(
            families=tuple(families),
            conflicts=tuple(conflicts),
            orphan_jpg_ids=tuple(orphans_jpg),
            orphan_raw_ids=tuple(orphans_raw),
        )
