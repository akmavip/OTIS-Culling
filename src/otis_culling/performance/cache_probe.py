"""v11.10 PD-03: ask the raw-observation cache before handing assets to lanes.

Source fingerprints are hashed on helper threads (read-only file access).
The observation key and the presence check run on the caller's thread because
the checkpoint SQLite connection belongs to it. A probe answer is advisory:
a hit that later fails to restore is measured by the serial path as before.
"""
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

from ..sources.fingerprints import FingerprintCancelled, capture_source_fingerprints


class CacheProbe:
    MAX_WORKERS = 4

    def __init__(self, store, settings, cancel, *, workers=None, hash_fn=None):
        self.store = store
        self.settings = settings
        self.cancel = cancel
        self.workers = max(1, min(self.MAX_WORKERS, workers or os.cpu_count() or 1))
        self.hash_fn = hash_fn or capture_source_fingerprints

    def _hash(self, asset):
        if self.cancel():
            return None
        try:
            return self.hash_fn((asset.path, *asset.companions), should_cancel=self.cancel,
                                purpose="probe") if self.hash_fn is capture_source_fingerprints else \
                self.hash_fn((asset.path, *asset.companions), should_cancel=self.cancel)
        except (FingerprintCancelled, OSError, ValueError):
            # Unreadable now: the lane measures it and reports the real error.
            return None

    def _hit(self, asset, fingerprints):
        if fingerprints is None:
            return False
        try:
            key = self.store.observation_key_for(asset, fingerprints, self.settings)
            return key is not None and bool(self.store.has_observation(key))
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
            return False

    def misses(self, assets):
        """Asset IDs without a stored observation, in no particular order."""
        assets = list(assets)
        if not assets:
            return set()
        from ..diagnostics import timing

        started = perf_counter()
        missed = set()
        executor = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="otis-cache-probe")
        try:
            futures = [executor.submit(self._hash, asset) for asset in assets]
            for asset, future in zip(assets, futures):
                if self.cancel():
                    raise FingerprintCancelled()
                fingerprints = future.result()
                if self.cancel():
                    raise FingerprintCancelled()
                if not self._hit(asset, fingerprints):
                    missed.add(asset.asset_id)
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
        timing.mark("V11_CACHE_PROBE", hits=len(assets) - len(missed), misses=len(missed),
                    probe_ms=round((perf_counter() - started) * 1000, 1))
        return missed
