"""Read-only decision-time hashes for every physical member of a photo family."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import stat
from typing import Callable, Iterable


class FingerprintCancelled(Exception):
    """The caller cancelled between read-only hash blocks."""


_io_gate = None


def set_io_gate(gate):
    """PR-02: bound concurrent full-file hash reads in lane processes.

    The gate is a semaphore-like object (acquire(timeout=)/release()).
    Coordinator/probe/prefetch paths stay ungated: they are already
    bounded by their own worker counts.
    """
    global _io_gate
    _io_gate = gate


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _safe_stat(path: Path):
    for part in (path, *path.parents):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & 0x400
        ):
            raise OSError("SOURCE_REPARSE_POINT")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise OSError("SOURCE_NOT_REGULAR_FILE")
    return info


def _hash_member(path, before, digest, should_cancel):
    """Read one member under its identity checks; returns (bytes, after)."""
    with path.open("rb") as source:
        if _identity(os.fstat(source.fileno())) != _identity(before):
            raise OSError("SOURCE_CHANGED_DURING_ANALYSIS")
        read_bytes = 0
        while True:
            if should_cancel is not None and should_cancel():
                raise FingerprintCancelled()
            block = source.read(1024 * 1024)
            if not block:
                break
            read_bytes += len(block)
            digest.update(block)
        after = os.fstat(source.fileno())
    return read_bytes, after


def capture_source_fingerprints(
    paths: Iterable[Path], should_cancel: Callable[[], bool] | None = None,
    *, purpose: str = "unspecified",
) -> dict[str, dict]:
    """Full SHA-256 per member. ``purpose`` only labels PR-00 counters:
    hash_calls and logical bytes actually read, per freshness boundary.
    It never changes what is verified."""
    from ..diagnostics import timing

    result = {}
    for path in dict.fromkeys(Path(member) for member in paths):
        before = _safe_stat(path)
        digest = sha256()
        gate = _io_gate
        if gate is not None:
            while not gate.acquire(timeout=0.05):
                if should_cancel is not None and should_cancel():
                    raise FingerprintCancelled()
        try:
            read_bytes, after = _hash_member(path, before, digest, should_cancel)
        finally:
            if gate is not None:
                gate.release()
        if _identity(before) != _identity(after) or (
            _identity(after) != _identity(_safe_stat(path))
        ):
            raise OSError("SOURCE_CHANGED_DURING_ANALYSIS")
        result[str(path)] = {
            "size_bytes": before.st_size,
            "mtime_ns": before.st_mtime_ns,
            "sha256": digest.hexdigest(),
        }
        timing.perf_count("hash_calls", purpose=purpose)
        timing.perf_count("logical_bytes", read_bytes, purpose=purpose)
    return result

def preview_metadata_matches(paths: Iterable[Path], saved: dict[str, dict]) -> bool:
    """Cheap rejection before hashing; metadata alone never verifies content."""
    paths = {str(path): Path(path) for path in paths}
    if not saved or paths.keys() != saved.keys():
        return False
    for name, path in paths.items():
        fingerprint = saved[name]
        if not isinstance(fingerprint, dict) or not isinstance(fingerprint.get("sha256"), str):
            return False
        try:
            info = _safe_stat(path)
        except OSError:
            return False
        if (info.st_size != fingerprint.get("size_bytes")
                or info.st_mtime_ns != fingerprint.get("mtime_ns")):
            return False
    return True
