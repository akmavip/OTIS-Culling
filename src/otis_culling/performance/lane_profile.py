"""v11.9 PD-06: per machine + media class lane statistics, used only to seed lane admission.

Never a decision input and never fatal: any read/write problem means "no seed".
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import tempfile
from datetime import datetime, timezone
from pathlib import Path

VERSION = 1
MAX_ENTRIES = 16


def machine_key():
    import psutil
    total = psutil.virtual_memory().total
    raw = "|".join(str(v) for v in (psutil.cpu_count(logical=False), psutil.cpu_count(logical=True),
                                    round(total / 1024 ** 3), platform.processor()))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def media_class(assets):
    """RAW/RASTER of the largest known asset + its size in 4 MP steps; None when unknown."""
    from ..workflows.adaptive_prefetch import media_dimensions
    best, kind = 0, None
    for asset in assets:
        try:
            size = media_dimensions(asset)
        except Exception:
            size = None
        if not size:
            continue
        pixels = size[0] * size[1]
        if pixels > best:
            best, kind = pixels, ("RAW" if getattr(asset, "media_type", None) == "RAW" else "RASTER")
    if not best:
        return None
    return f"{kind}-{int(round(best / 1e6 / 4)) * 4}"


def _load(path):
    try:
        obj = json.loads(Path(path).read_text(encoding="utf-8-sig"))  # tolerate a BOM from editors
        if isinstance(obj, dict) and obj.get("version") == VERSION and isinstance(obj.get("entries"), dict):
            return obj
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def read_lane_profile(path, machine, media):
    obj = _load(path)
    entry = obj["entries"].get(f"{machine}|{media}") if obj else None
    if not isinstance(entry, dict):
        return None
    if not all(type(entry.get(k)) is int and entry[k] > 0 for k in ("typical", "spike", "samples")):
        return None
    return entry


def write_lane_profile(path, machine, media, *, typical, spike, samples, max_pixels):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    obj = _load(path) or {"version": VERSION, "entries": {}}
    entries = obj["entries"]
    entries[f"{machine}|{media}"] = {
        "typical": int(typical), "spike": int(spike), "samples": int(samples),
        "max_pixels": int(max_pixels), "updated_utc": datetime.now(timezone.utc).isoformat()}
    if len(entries) > MAX_ENTRIES:
        for key in sorted(entries, key=lambda k: entries[k].get("updated_utc", ""))[:len(entries) - MAX_ENTRIES]:
            entries.pop(key)
    fd, tmp = tempfile.mkstemp(prefix=".lane-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, allow_nan=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
    return obj
