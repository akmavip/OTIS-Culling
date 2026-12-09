"""Process-local, bounded reuse of verified source pixels and scalar comparisons."""
from __future__ import annotations

from functools import lru_cache
from hashlib import file_digest
import os

from ..sources.fingerprints import _identity, _safe_stat


class _Unavailable(Exception):
    """An unavailable source can recover. Never memoize a failed read."""


def _source_key(record):
    path = record.asset.path
    expected = record.source_fingerprints.get(str(path), {}).get("sha256")
    if record.asset.media_type == "RAW" or not isinstance(expected, str) or len(expected) != 64:
        raise _Unavailable
    # A replacement can preserve size and mtime. Windows ctime is also not a
    # reliable content version. Check actual bytes and read access even on hits.
    identity = _identity(_safe_stat(path))
    with path.open("rb") as stream:
        if (_identity(os.fstat(stream.fileno())) != identity
                or file_digest(stream, "sha256").hexdigest() != expected
                or _identity(os.fstat(stream.fileno())) != identity):
            raise _Unavailable
    if _identity(_safe_stat(path)) != identity:
        raise _Unavailable
    return path, expected, identity


@lru_cache(maxsize=24)
def _pixels(key, decode):
    image = decode(*key)
    if image is None:
        raise _Unavailable
    return image


def preview(record, decode):
    try:
        return _pixels(_source_key(record), decode)
    except (OSError, _Unavailable):
        return None


@lru_cache(maxsize=8192)
def _comparison(version, left, right, decode, measure, params):
    return measure(_pixels(left, decode), _pixels(right, decode), *params)


def compare_sources(left, right, decode, measure, *params):
    # Order matters for the template search. A rubric change still reevaluates
    # the subject evidence, thresholds and decision on each call.
    try:
        return _comparison(1, _source_key(left), _source_key(right), decode, measure, params)
    except (OSError, _Unavailable):
        return None
