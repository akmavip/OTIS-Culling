"""V9 Phase 2: trusted camera clocks, never filesystem mtime as capture time."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from math import isfinite


def capture_clock(exif, camera):
    def value(tag):
        return camera.get(tag) or exif.get(tag)

    raw = value(36867)  # DateTimeOriginal only, not edit timestamp.
    serial = value(42033)
    make, model = value(271), value(272)
    if not raw:
        return None
    has_serial = isinstance(serial, str) and bool(serial.strip())
    subsec = str(value(37521) or "").strip()
    offset = value(36881)
    number = value(37393)
    has_sequence = type(number) is int and number >= 0
    # V9_AB_PATCH: EXIF original + precise clock and camera model within one
    # folder can propose candidates, not prove a unique physical camera.
    if not has_serial and (not all(isinstance(v,str) and v.strip() for v in (make,model))
                           or not isinstance(offset,str) or not offset.strip()
                           or not (subsec.isdigit() or has_sequence)):
        return None
    stream_parts = (make,model,serial) if has_serial else ("MODEL_FOLDER",make,model,offset)
    stream = sha256("|".join(str(v or "").strip() for v in stream_parts).encode()).hexdigest()
    try:
        parsed = datetime.strptime(str(raw).strip(), "%Y:%m:%d %H:%M:%S")
        subsec = str(value(37521) or "").strip()
        if subsec.isdigit():
            parsed += timedelta(microseconds=int(subsec[:6].ljust(6, "0")))
        offset = value(36881)
        if offset:
            parsed = datetime.strptime(parsed.strftime("%Y:%m:%d %H:%M:%S") + " " + str(offset).strip(),
                                       "%Y:%m:%d %H:%M:%S %z").replace(microsecond=parsed.microsecond)
            seconds = parsed.timestamp()
            kind = "UTC"
        else:
            # Numeric local-clock axis, deliberately not a UTC timestamp.
            seconds = (parsed - datetime(1970, 1, 1)).total_seconds()
            kind = "LOCAL"
    except (ValueError, TypeError, OverflowError):
        return None
    number = value(37393)  # EXIF ImageNumber; no arbitrary filename inference.
    return dict(version=1, stream=stream, kind=kind, seconds=seconds,
                sequence=number if type(number) is int and number >= 0 else None,
                confidence="SERIAL" if has_serial else "MODEL_FOLDER")


def clock_for(asset):
    evidence = getattr(asset, "capture_clock", None)
    if not isinstance(evidence, dict) or evidence.get("version") != 1:
        return None
    sec, stream, kind = (evidence.get(k) for k in ("seconds", "stream", "kind"))
    if (type(sec) not in (int, float) or not isfinite(sec) or sec <= 0
            or not isinstance(stream, str) or len(stream) != 64 or kind not in ("UTC", "LOCAL")):
        return None
    return (str(asset.root), str(asset.path.parent), stream, kind), sec, evidence.get("sequence")


def chronological_runs(records):
    """Separate camera streams, ambiguous ties and verified sequence resets."""
    streams = defaultdict(list)
    unknown = []
    for record in records:
        clock = clock_for(record.asset)
        if clock is None:
            unknown.append(record)
        else:
            key, seconds, seq = clock
            streams[key].append((seconds, seq if type(seq) is int else None, record))
    for key in sorted(streams):
        rows = sorted(streams[key], key=lambda x: (x[0], x[1] if x[1] is not None else -1,
                                                    x[2].asset.asset_id))
        run = []
        for i, (seconds, seq, record) in enumerate(rows):
            tied = ((i and rows[i-1][0] == seconds and (seq is None or rows[i-1][1] is None
                                                        or seq == rows[i-1][1]))
                    or (i+1 < len(rows) and rows[i+1][0] == seconds and (seq is None
                              or rows[i+1][1] is None or seq == rows[i+1][1])))
            reset = i and seq is not None and rows[i-1][1] is not None and seq <= rows[i-1][1]
            if (tied or reset) and run:
                yield run
                run = []
            if tied:
                yield [(seconds, record)]
            else:
                run.append((seconds, record))
        if run:
            yield run
    for record in sorted(unknown, key=lambda r:r.asset.asset_id):
        yield [(None, record)]
