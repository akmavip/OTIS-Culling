"""Read JPEG EXIF without inventing timezone or altering the source photo."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from PIL import Image


@dataclass(frozen=True)
class ExifObservation:
    width: int
    height: int
    orientation: int | None
    captured_at_utc: datetime
    timestamp_confidence: str
    capture_clock: dict | None = None


def upright_size(width: int, height: int, orientation: int | None) -> tuple[int, int]:
    """Display size corresponding to the same EXIF transform as the decoder."""
    return (height, width) if orientation in (5, 6, 7, 8) else (width, height)


def inspect_raw_capture(path: Path, fallback_mtime: float) -> ExifObservation | None:
    """Header-only RAW reader; preserve trustworthy original clock and geometry."""
    from .raw_header import read_tiff_raw, raw_geometry
    try:
        exif, camera = read_tiff_raw(path)
        geometry = raw_geometry(exif, camera)
        for tags in (exif, camera):
            serial = tags.get(42033)
            if isinstance(serial, str) and not serial.strip().strip("0"):
                tags.pop(42033, None)
            tags.pop(37393, None)
        from .capture_timeline import capture_clock
        clock = capture_clock(exif, camera)
        if clock:
            utc = clock["kind"] == "UTC"
            captured = datetime.fromtimestamp(clock["seconds"] if utc else fallback_mtime, timezone.utc)
            width, height, orientation = geometry or (0, 0, exif.get(274))
            return ExifObservation(width, height, orientation, captured,
                                   "EXIF" if utc else "FALLBACK_MTIME", clock)
    except (OSError, ValueError, TypeError, RuntimeError, OverflowError):
        pass
    # Other supported camera formats retain the old reader and safe fallback.
    try:
        with Image.open(path) as image:
            # No full decode and no file writes. Only original capture tags.
            exif=dict(image.getexif())
            camera=dict(image.getexif().get_ifd(34665)) if 34665 in exif else {}
            for tags in (exif,camera):
                serial=tags.get(42033)
                if isinstance(serial,str) and not serial.strip().strip("0"):
                    tags.pop(42033,None)
                # ImageNumber/constant shutter metadata are not used as evidence.
                tags.pop(37393,None)
            from .capture_timeline import capture_clock
            clock=capture_clock(exif,camera)
            if not clock:return None
            utc=clock["kind"]=="UTC"
            captured=datetime.fromtimestamp(clock["seconds"] if utc else fallback_mtime,timezone.utc)
            orientation=exif.get(274)
            return ExifObservation(0,0,orientation,captured,
                                   "EXIF" if utc else "FALLBACK_MTIME",clock)
    except (OSError,ValueError,TypeError,RuntimeError,OverflowError,SyntaxError,Image.DecompressionBombError):
        return None


def inspect_jpeg(path: Path, fallback_mtime: float) -> ExifObservation:
    # Image.open parses JPEG headers and EXIF; it does not write the source.
    with Image.open(path) as image:
        width, height = image.size
        exif = image.getexif()
        orientation = exif.get(274)
        if orientation is not None:
            orientation = int(orientation)
        # Cameras store DateTimeOriginal and its UTC offset together in ExifIFD.
        # Some writers put these tags in IFD0. Preserve those files as well.
        camera = exif.get_ifd(34665) if 34665 in exif else {}
        from .capture_timeline import capture_clock
        clock = capture_clock(exif, camera)
        raw_time = camera.get(36867) or exif.get(36867)
        if raw_time is not None:
            raw_offset = camera.get(36881) or exif.get(36881)
        else:
            raw_time = exif.get(306)
            raw_offset = camera.get(36880) or exif.get(36880)
        if isinstance(raw_time, str) and isinstance(raw_offset, str):
            try:
                parsed = datetime.strptime(
                    raw_time.strip() + " " + raw_offset.strip(),
                    "%Y:%m:%d %H:%M:%S %z",
                )
                subsec = camera.get(37521) or exif.get(37521)
                digits = subsec.strip() if isinstance(subsec, str) else ""
                if digits.isdigit():
                    parsed += timedelta(seconds=int(digits) / 10 ** len(digits))
                return ExifObservation(
                    width, height, orientation,
                    parsed.astimezone(timezone.utc), "EXIF", clock
                )
            except ValueError:
                pass
        # An EXIF datetime without OffsetTimeOriginal is LOCAL camera time,
        # not UTC. Use file mtime but explicitly downgrade confidence.
        return ExifObservation(
            width, height, orientation,
            datetime.fromtimestamp(fallback_mtime,timezone.utc),
            "FALLBACK_MTIME", clock,
        )
