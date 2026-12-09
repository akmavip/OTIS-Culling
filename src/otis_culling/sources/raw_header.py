"""Bounded TIFF/EXIF metadata for RAW files; never decode sensor data here."""
from __future__ import annotations

import struct
from pathlib import Path

# Original EXIF, not file timestamps or synthetic sequence numbers.
_TAGS = frozenset((271, 272, 274, 34665, 36867, 36881, 37521, 42033, 40962, 40963))
_MAX_ENTRIES = 4096
_MAX_VALUE = 4096
_MAX_PIXELS = 80_000_000


def read_tiff_raw(path):
    """Return (IFD0, ExifIFD), or raise ValueError for unsupported/malformed input.

    ARW/NEF/DNG/CR2 may use classic TIFF. Never interpret proprietary CR3/RAF
    offsets as TIFF. Only selected tags, bounded seek/read; no recursion.
    """
    with Path(path).open("rb") as stream:
        size = stream.seek(0, 2)

        def read_at(offset, count):
            if offset < 0 or count < 0 or offset + count > size:
                raise ValueError("RAW_HEADER_RANGE")
            stream.seek(offset)
            data = stream.read(count)
            if len(data) != count:
                raise ValueError("RAW_HEADER_TRUNCATED")
            return data

        head = read_at(0, 8)
        endian = {b"II": "<", b"MM": ">"}.get(head[:2])
        if endian is None or struct.unpack(endian + "H", head[2:4])[0] != 42:
            raise ValueError("RAW_HEADER_NOT_CLASSIC_TIFF")

        def ifd(offset):
            if offset < 8:
                raise ValueError("RAW_HEADER_IFD_OFFSET")
            count = struct.unpack(endian + "H", read_at(offset, 2))[0]
            if count > _MAX_ENTRIES:
                raise ValueError("RAW_HEADER_IFD_LIMIT")
            table = read_at(offset + 2, count * 12)
            result = {}
            for i in range(count):
                tag, kind, length = struct.unpack_from(endian + "HHI", table, 12 * i)
                if tag not in _TAGS:
                    continue
                width = {2: 1, 3: 2, 4: 4, 13: 4}.get(kind, 0)
                nbytes = width * length
                if not 0 < nbytes <= _MAX_VALUE:
                    continue
                data = table[12*i+8:12*i+12]
                data = (read_at(struct.unpack(endian + "I", data)[0], nbytes)
                        if nbytes > 4 else data[:nbytes])
                if kind == 2:
                    result[tag] = data.rstrip(b"\x00").decode("ascii", "replace").strip()
                elif length == 1:
                    result[tag] = struct.unpack(endian + ("H" if kind == 3 else "I"), data)[0]
            return result

        main_offset = struct.unpack(endian + "I", head[4:8])[0]
        main = ifd(main_offset)
        exif_offset = main.get(34665)
        if exif_offset == main_offset:
            raise ValueError("RAW_HEADER_IFD_CYCLE")
        camera = ifd(exif_offset) if isinstance(exif_offset, int) else {}
        return main, camera


def raw_geometry(main, camera):
    """EXIF image pixel dimensions (not sensor padding or preview dimensions)."""
    w, h = camera.get(40962), camera.get(40963)
    orientation = main.get(274)
    if (type(w) is not int or type(h) is not int or min(w,h) <= 0
            or w*h > _MAX_PIXELS or orientation not in range(1, 9)):
        return None
    return (w,h,orientation)


def raw_dimensions(path):
    try:
        geo = raw_geometry(*read_tiff_raw(path))
        if geo is not None:
            return geo[:2]
    except (OSError, ValueError, TypeError, OverflowError, struct.error):
        pass
    return None
