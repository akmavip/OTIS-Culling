"""v11.10 PD-03 + PR-03: ask the raw-observation cache before lanes.

Source fingerprints are hashed on helper threads (read-only file access).
The observation key and the presence check run on the caller's thread because
the checkpoint SQLite connection belongs to it. A probe answer is advisory:
a hit that later fails to restore is measured by the serial path as before.

PR-03 (plan 8.1): when the observation store is provably empty the probe
hash is skipped entirely; unknown/error keeps the old probing path. The
hash executor lives for the whole run. Results are typed and keep their
fingerprints, but a ProbeResult is never an authority for inference: the
lane/serial path still verifies the family at its own boundary (plan 8.2
reuse needs a separate data-binding proof).
"""
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from time import perf_counter

from ..sources.fingerprints import FingerprintCancelled, capture_source_fingerprints


@dataclass(frozen=True)
class ProbeResult:
    asset_id: str
    family: tuple            # exact ordered member paths that were hashed
    fingerprints: dict | None
    hit: bool
    generation: int          # probe call identity within the run
    error: str | None = None


class CacheProbe:
    MAX_WORKERS = 4

    def __init__(self, store, settings, cancel, *, workers=None, hash_fn=None):
        self.store = store
        self.settings = settings
        self.cancel = cancel
        self.workers = max(1, min(self.MAX_WORKERS, workers or os.cpu_count() or 1))
        self.hash_fn = hash_fn or capture_source_fingerprints
        self._executor = None
        self._generation = 0
        self._closed = False

    def _hash(self, asset):
        if self.cancel():
            return None
        try:
            if self.hash_fn is capture_source_fingerprints:
                return self.hash_fn((asset.path, *asset.companions),
                                    should_cancel=self.cancel, purpose="probe")
            return self.hash_fn((asset.path, *asset.companions),
                                should_cancel=self.cancel)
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

    def _store_provably_empty(self):
        """True only on positive proof; missing method/error means unknown."""
        check = getattr(self.store, "has_any_observation", None)
        if check is None:
            return False
        try:
            return check() is False
        except Exception:
            return False

    def _ensure_executor(self):
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=self.workers, thread_name_prefix="otis-cache-probe")
        return self._executor

    def probe(self, assets):
        """Typed probe results in input order."""
        assets = list(assets)
        if not assets:
            return ()
        from ..diagnostics import timing

        self._generation += 1
        generation = self._generation
        started = perf_counter()
        if self._store_provably_empty():
            timing.perf_count("avoided_probe", len(assets))
            timing.mark("V11_CACHE_PROBE", hits=0, misses=len(assets),
                        avoided_probe=len(assets),
                        probe_ms=round((perf_counter() - started) * 1000, 1))
            return tuple(
                ProbeResult(asset.asset_id, (asset.path, *asset.companions),
                            None, False, generation)
                for asset in assets)
        executor = self._ensure_executor()
        futures = [executor.submit(copy_context().run, self._hash, asset) for asset in assets]
        results = []
        try:
            for asset, future in zip(assets, futures):
                if self.cancel():
                    raise FingerprintCancelled()
                fingerprints = future.result()
                if self.cancel():
                    raise FingerprintCancelled()
                results.append(ProbeResult(
                    asset.asset_id, (asset.path, *asset.companions), fingerprints,
                    self._hit(asset, fingerprints), generation,
                    error=None if fingerprints is not None else "HASH_UNAVAILABLE"))
        except FingerprintCancelled:
            self.close()   # run executor dies with the cancelled run
            raise
        hits = sum(1 for r in results if r.hit)
        timing.perf_count("cache_lookup", len(results) - hits,
                          namespace="probe", result="miss")
        if hits:
            timing.perf_count("cache_lookup", hits, namespace="probe", result="hit")
        timing.mark("V11_CACHE_PROBE", hits=hits, misses=len(results) - hits,
                    probe_ms=round((perf_counter() - started) * 1000, 1))
        return tuple(results)

    def misses(self, assets):
        """Asset IDs without a stored observation, in no particular order."""
        return {r.asset_id for r in self.probe(assets) if not r.hit}

    def close(self):
        """Release the run executor; safe to call more than once."""
        executor, self._executor = self._executor, None
        self._closed = True
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
