"""Single-pass discovery and scoring with a canonical final family manifest."""
from __future__ import annotations

from collections import defaultdict, deque
from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha1
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread

from ..domain.contracts import SourceMode, SourceRoot, SourceRoots
from ..engine import analyze_asset, apply_duplicate_groups, finalize_groups
from ..sources.compat import to_legacy_assets
from ..sources.fingerprints import FingerprintCancelled
from ..sources.scanner import ScanOptions, SourceScanner, pair_physical
from .events import RunPhase


# v11.10 PD-09: False restores the pre-v11.10 ordinary path (serial/prefetch/cache).
ORDINARY_POOL_ENABLED = True
# PR-01 rollback: False restores the per-batch drain coordinator.
CONTINUOUS_POOL_ENABLED = True



def _parallel_final_fingerprints(manifest, *, workers, should_cancel):
    """Hash every final family concurrently; decisions stay sequential.

    Returns {asset_id: fingerprints | None}. None means capture failed
    and the sequential score must reproduce the baseline error row.
    This is the same full SHA-256 final verification as before, only
    overlapped across families at manifest closure.
    """
    from concurrent.futures import ThreadPoolExecutor

    from ..sources.fingerprints import capture_source_fingerprints

    def capture(asset):
        try:
            return asset.asset_id, capture_source_fingerprints(
                (asset.path, *asset.companions), should_cancel, purpose="final")
        except FingerprintCancelled:
            raise
        except Exception:
            return asset.asset_id, None

    if workers <= 1 or len(manifest) <= 1:
        return dict(capture(asset) for asset in manifest)
    from contextvars import copy_context
    with ThreadPoolExecutor(max_workers=workers,
                            thread_name_prefix="otis-final-hash") as executor:
        # Per-task context copy so perf counters land in the run counters.
        futures = [executor.submit(copy_context().run, capture, asset)
                   for asset in manifest]
        return dict(future.result() for future in futures)

def pool_mode(cold_prep, force_cold, resume_cached, parallel, selector, analyzer_ok):
    """v11.10 PD-01: FRESH keeps the pre-v11.10 gate; ORDINARY is the plain Analyze button."""
    if not (cold_prep and parallel and selector == 4 and analyzer_ok):
        return None
    if force_cold:
        return "FRESH"
    if not resume_cached and ORDINARY_POOL_ENABLED:
        return "ORDINARY"
    return None


def _to_pool(asset, records, misses):
    return (asset.asset_id not in records and not asset.pair_conflict
            and (misses is None or asset.asset_id in misses))


def pool_candidates(items, records, misses):
    """v11.10 PD-02: assets the lanes score; cache hits (absent from misses) stay serial."""
    return [asset for asset in items if _to_pool(asset, records, misses)]


def route_scored(items, records, misses, scored_iter):
    """Pair each asset with its lane result (None: score serially), strictly in order."""
    for asset in items:
        scored = None
        if _to_pool(asset, records, misses):
            current, scored = next(scored_iter)
            if current is not asset:
                raise RuntimeError("ANALYSIS_ORDER_MISMATCH")
        yield asset, scored


def source_roots(jpg_folder, raw_folder, mode):
    def root(folder, kind):
        if folder is None:
            return None
        path = Path(folder)
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("UNSAFE_ROOT_REPARSE_POINT")
        path = path.resolve(strict=True)
        key = sha1((kind + "|" + str(path).casefold()).encode("utf-8")).hexdigest()[:20]
        return SourceRoot(key, path, kind)

    return SourceRoots(root(jpg_folder, "JPG"), root(raw_folder, "RAW"), SourceMode(mode))


def scan_events(scanner, roots, options, should_cancel, progress_clock=None, *, on_discovery_complete=None, tick_seconds=None):
    """Scan once and deliver batches in order. Closing the consumer joins it."""
    # The scanner already retains the metadata for its final manifest. With live
    # progress, queue those same references so inference cannot stall discovery.
    queue = Queue(maxsize=0 if on_discovery_complete is not None else 2)
    stop = Event()

    class Token:
        def is_cancelled(self):
            return stop.is_set() or should_cancel()

    token = Token()

    def put(kind, value):
        while not token.is_cancelled():
            try:
                queue.put((kind, value), timeout=.05)
                return
            except Full:
                continue
        raise FingerprintCancelled()

    def produce():
        with progress_clock.participant() if progress_clock is not None else nullcontext():
            try:
                report = scanner.scan(roots, options, token, on_batch=lambda batch: put("batch", batch))
                if on_discovery_complete is not None and not token.is_cancelled():
                    on_discovery_complete(tuple(asset.asset_id for asset in report.assets))
                put("complete", report)
            except Exception as exc:
                if not token.is_cancelled():
                    put("error", exc)

    worker = Thread(target=produce, name="OTIS source enumeration")
    worker.start()
    try:
        while not token.is_cancelled():
            try:
                kind, value = queue.get(timeout=tick_seconds or .05)
            except Empty:
                if tick_seconds:
                    # PR-01: let the coordinator commit ready results while
                    # discovery is slow, instead of blocking on the scanner.
                    yield "tick", None
                continue
            if kind == "error":
                raise value
            yield kind, value
            if kind == "complete":
                return
        raise FingerprintCancelled()
    finally:
        stop.set()
        worker.join()


def _analyze_stream(roots, settings, *, face_analyzer=None, checkpoint_store=None,
                   resume_cached=False, force_cold=False, should_cancel=lambda: False, on_found=None,
                   on_photo=None, on_progress=None, on_live_groups=None, on_manifest=None,
                   scanner=None, on_group_progress=None, on_sample=None, on_phase=None,
                   progress_clock=None, on_discovery_complete=None, strategy=None):
    """Score known primaries as entries arrive and verify the final exact member set."""
    options = ScanOptions(recursive=settings.recursive_scan, exact_case_ids=True)
    if checkpoint_store is not None and (force_cold or not resume_cached):
        checkpoint_store.clear()
    # A deliberate warm pass needs complete families before measuring a cache
    # miss. Discovery/progress still stream on the ordinary fresh-scan path.
    warm_manifest = (resume_cached and not force_cold
                     and getattr(checkpoint_store, "raw_observations_configured", False))
    by_stem = defaultdict(list)
    records = {}
    recent = deque(maxlen=128)
    published = set()
    raw_reused = set()
    samples = {}
    family_counts = {}
    found = 0

    from ..otis_profiles import delivery_selector_version
    from .adaptive_prefetch import ordered_prepared
    cold_prep=(strategy is not None and strategy.auto and not resume_cached and not warm_manifest
               and (delivery_selector_version(settings.decision_policy)==4 or force_cold or checkpoint_store is None
                    or not getattr(checkpoint_store,"raw_observations_configured",False))
               and delivery_selector_version(settings.decision_policy) in (3,4))

    pool=None
    probe=None
    selector=delivery_selector_version(settings.decision_policy)
    parallel=bool(cold_prep and strategy.parallel_analysis)
    analyzer_ok=False
    if parallel and selector==4:
        from ..models.isolated_face import IsolatedFaceAnalyzer
        analyzer_ok=type(face_analyzer) is IsolatedFaceAnalyzer and face_analyzer.available
    mode=pool_mode(cold_prep,force_cold,resume_cached,parallel,selector,analyzer_ok)
    if mode is not None:
        from ..performance.analysis_pool import OrderedAnalysisPool
        store_path=getattr(checkpoint_store,"path",None)
        pool=OrderedAnalysisPool(face_analyzer,settings,strategy,should_cancel,
                                 profile_path=(store_path.parent/"lane-profile.json") if store_path else None)
        # v11.10 PD-02/PD-03: ordinary runs keep cache hits on the serial reuse path.
        if mode=="ORDINARY" and getattr(checkpoint_store,"raw_observations_configured",False):
            from ..performance.cache_probe import CacheProbe
            probe=CacheProbe(checkpoint_store,settings,should_cancel)
    from ..diagnostics import timing as _timing
    _timing.mark("V11_ANALYSIS_MODE",mode=f"{mode}_POOL" if mode else "SERIAL",cold_prep=bool(cold_prep),
                 force_cold=bool(force_cold),resume_cached=bool(resume_cached),parallel=parallel,
                 selector=selector,analyzer_ok=bool(analyzer_ok),cache_probe=probe is not None)

    # v11.7 PD-05: stream scene finalization while lanes are scoring. Only
    # in the pool path; the serial path is untouched.
    scene_stream=None
    if pool is not None:
        from ..culling.groups import DuplicateService
        from ..models.embeddings import CandidateVerifier
        verifier=(CandidateVerifier.configured(store=checkpoint_store,should_cancel=should_cancel,
                                               read_vectors=not force_cold)
                  if settings.duplicate_sensitivity>0 else None)
        scene_service=DuplicateService(verifier,should_cancel=should_cancel,on_progress=None)
        from ..culling.scenes import SceneStream
        scene_stream=SceneStream(settings,scene_service)

    def score(asset, *, final=False, publish=True, prepared=None, scored=None):
        prior = records.get(asset.asset_id)
        if (not final and prior is not None and prior.asset.companions == asset.companions
                and prior.asset.pair_conflict == asset.pair_conflict):
            return
        # The final pass verifies every physical member by hash. A changed primary
        # invalidates visual evidence, whereas a new RAW/XMP only updates its family.
        captured = []
        from ..diagnostics import timing
        fields={"asset_id":asset.asset_id} if timing.current_shoot_trace() is not None else {}
        with timing.scoped_fields(**fields):
            if scored is not None and prior is None and not final:
                row=scored.row
                for event,values in scored.events:
                    timing.mark(event,**values,worker_pid=scored.worker_pid)
                timing.mark("V11_WORKER_RESULT",worker_pid=scored.worker_pid,elapsed_ms=scored.elapsed*1000)
                if on_sample is not None:
                    from .events import progress_outcome
                    from time import monotonic
                    ended=progress_clock.now() if progress_clock is not None else monotonic()
                    captured.append((asset.asset_id,max(0,ended-scored.elapsed),ended,
                                     progress_outcome(row),"INFERENCE"))
            else:
                row = analyze_asset(asset, settings, prior=prior, face_analyzer=face_analyzer,
                                    should_cancel=should_cancel, checkpoint_store=checkpoint_store,
                                    resume_cached=resume_cached, force_cold=force_cold,
                                    raw_reused=raw_reused, publish_raw=final,
                                    on_sample=captured.append if on_sample is not None else None,
                                    active_time=progress_clock.now if progress_clock is not None else None,
                                    **({"prepared":prepared,"strategy":strategy} if cold_prep and not final else {}))
            if should_cancel():
                raise FingerprintCancelled()
            # The worker already durably wrote the prior row. Compare the complete
            # verified result so metadata, evidence and error changes still persist.
            # v11.7 PD-09: coordinator cost per asset (checkpoint put + publish).
            coord_start=None
            if pool is not None:
                from time import perf_counter
                coord_start=perf_counter()
            if checkpoint_store is not None and row != prior:
                timing.perf_count("db_writes", kind="checkpoint_put")
                if fields:
                    timing.measure_call("ASSET_CHECKPOINT_PUT",checkpoint_store.put,row)
                else:
                    checkpoint_store.put(row)
        records[asset.asset_id] = row
        sample_changed = False
        if captured:
            sample = captured[0]
            previous = samples.get(asset.asset_id)
            sample_changed = previous is None or sample[3] != previous[3]
            if sample_changed:
                samples[asset.asset_id] = sample
        if not publish:
            if coord_start is not None:
                timing.mark("V11_COORDINATOR_ASSET", asset_id=asset.asset_id,
                            elapsed_ms=round((perf_counter() - coord_start) * 1000, 3))
            return
        first = asset.asset_id not in published
        published.add(asset.asset_id)
        # A RAW primary can be scored before its canonical membership is known.
        # Publish its original sample only if the final manifest keeps that ID.
        if on_sample is not None and (first or sample_changed):
            on_sample(samples[asset.asset_id])
        changed = first or (row.source_fingerprints, row.status, row.asset) != (
            prior.source_fingerprints, prior.status, prior.asset)
        if changed and on_photo:
            on_photo(deepcopy(row), len(published), 0)
        if coord_start is not None:
            timing.mark("V11_COORDINATOR_ASSET", asset_id=asset.asset_id,
                        elapsed_ms=round((perf_counter() - coord_start) * 1000, 3))
        if first:
            recent.append(asset.asset_id)
            n = len(published)
            if on_live_groups and n >= 2 and (n <= 16 or n % (64 if pool else 16) == 0):
                snapshots = deepcopy([records[key] for key in recent])
                apply_duplicate_groups(snapshots, settings, provisional=True)
                on_live_groups(snapshots)

    def paired_batch(value):
        nonlocal found
        touched = set()
        for member in value:
            rel = Path(member.relative_path)
            key = rel.parent.as_posix().casefold(), rel.stem.casefold()
            touched.add(key)
            by_stem[key].append(member)
        paired = [(key, pair_physical(by_stem[key], roots.mode)) for key in sorted(touched)]
        for key, report in paired:
            count = len(report.assets)
            found += count - family_counts.get(key, 0)
            family_counts[key] = count
        if on_found:
            on_found(found)
        return paired

    def final_pass(value):
        if pool is not None:
            pool.close()
        by_stem.clear()
        manifest = to_legacy_assets(value, roots)
        diagnostics = (*value.diagnostics, *value.pairing.conflicts)
        if on_manifest:
            on_manifest(manifest, diagnostics)
        from ..diagnostics import timing
        # Progress callbacks and other processes can modify later files.
        # Verify at the point each family is consumed, never from a batch snapshot.
        timing.mark("FINAL_VERIFY_START", photos=len(manifest))
        for i, asset in enumerate(manifest, 1):
            score(asset, final=True)
            if on_progress:
                on_progress(i, len(manifest))
        timing.mark("FINAL_VERIFY_END", photos=len(manifest))
        ordered = [records[a.asset_id] for a in manifest]
        timing.mark("FINALIZE_START", photos=len(ordered))
        if on_phase is not None:
            on_phase(RunPhase.GROUPING)
        finalize_groups(ordered, settings, checkpoint_store, should_cancel, on_group_progress,
                        force_cold=force_cold, **({"strategy":strategy} if cold_prep else {}),
                        streamed_scenes=(scene_stream.closed_snapshot() if scene_stream is not None else None))
        timing.mark("FINALIZE_END")
        return ordered

    def pool_loop(events):
        """PR-01 continuous coordinator.

        Discovery batches are admitted to the pool as they arrive (bounded
        by REORDER_CAP submitted-not-committed); commits stay in discovery
        order. A slow head therefore never stops later batches being
        dispatched, and cache hits/conflicts commit serially while lanes
        keep scoring admitted misses. RAW-first primaries in JPG+RAW mode
        are deferred, not measured: a later JPG replaces them for free,
        and a true RAW-only asset is submitted once the manifest closes.
        Companion-only touches of an already-scored primary are verified
        by the final pass instead of re-scoring provisionally.
        """
        from ..diagnostics import timing
        cap = max(1, int(getattr(pool, "REORDER_CAP", 24)))
        inbox = deque()
        pending = deque()
        deferred = {}
        inflight = 0
        submitted = 0
        committed = 0
        max_inflight = 0

        scene_dirty = False
        active = set()

        def identity(asset):
            return asset.asset_id, asset.path, asset.pair_conflict

        def unit_done(unit):
            nonlocal scene_dirty
            key, report = unit["key"], unit["report"]
            primary_ids = {a.asset_id for a in report.assets}
            for member in by_stem.get(key, ()):
                if member.media_type == "RAW" and member.asset_id not in primary_ids:
                    records.pop(member.asset_id, None)
                    samples.pop(member.asset_id, None)
                    if scene_stream is not None:
                        scene_stream.discard(member.asset_id)
                    held = deferred.get(key)
                    if held is not None and held.asset_id == member.asset_id:
                        deferred.pop(key, None)
            if scene_stream is not None:
                for asset in report.assets:
                    if asset.asset_id in records:
                        scene_stream.add(records[asset.asset_id])
                scene_dirty = True

        def commit(entry, scored):
            nonlocal committed
            asset = entry["asset"]
            active.discard(identity(asset))
            stable = asset.media_type != "RAW" or roots.mode == SourceMode.RAW_ONLY
            score(asset, publish=stable, scored=scored)
            committed += 1
            timing.perf_count("committed")
            unit = entry["unit"]
            unit["remaining"] -= 1
            if unit["remaining"] == 0:
                unit_done(unit)

        def admit(unit, misses):
            nonlocal inflight, submitted, max_inflight
            key, report, items = unit
            kinds = []
            for asset in items:
                if identity(asset) in active:
                    timing.perf_count("coalesced_primary")
                    continue
                prior = records.get(asset.asset_id)
                if (prior is not None and prior.asset.path == asset.path
                        and prior.asset.pair_conflict == asset.pair_conflict):
                    kinds.append((asset, "skip"))       # final pass verifies family
                elif (asset.media_type == "RAW" and roots.mode != SourceMode.RAW_ONLY
                        and prior is None):
                    deferred[key] = asset               # may still gain a JPG
                    kinds.append((asset, "deferred"))
                else:
                    kinds.append((asset, "candidate"))
            unit_obj = {"key": key, "report": report, "remaining": 0}
            for asset, kind in kinds:
                if kind != "candidate":
                    continue
                if not pool.disabled and _to_pool(asset, records, misses):
                    seq = pool.submit(asset)
                    submitted += 1
                    timing.perf_count("admitted")
                    inflight += 1
                    max_inflight = max(max_inflight, inflight)
                else:
                    seq = None                          # hit/conflict/fallback: serial
                active.add(identity(asset))
                pending.append({"asset": asset, "seq": seq, "unit": unit_obj})
                unit_obj["remaining"] += 1
            if unit_obj["remaining"] == 0:
                unit_done(unit_obj)

        def commit_ready(wait=False):
            nonlocal inflight, scene_dirty
            progressed = False
            while pending:
                entry = pending[0]
                if entry["seq"] is None:
                    pending.popleft()
                    commit(entry, None)
                    progressed = True
                    continue
                ready, scored = pool.poll(entry["seq"], timeout=0.02 if wait else 0)
                if not ready:
                    break
                pending.popleft()
                inflight -= 1
                commit(entry, scored)
                progressed = True
                wait = False
            if scene_dirty:
                scene_stream.finalize_ready(records)
                scene_dirty = False
            return progressed

        complete = None
        while complete is None:
            if should_cancel():
                raise FingerprintCancelled()
            window = []
            slots = cap - len(pending)
            while inbox and slots > 0:
                unit = inbox[0]
                if len(unit[2]) > slots and (pending or window):
                    break
                slots -= len(unit[2])
                window.append(inbox.popleft())
            misses = None
            if probe is not None and window:
                candidates = [a for _, _, items in window for a in items
                              if identity(a) not in active
                              and (a.media_type != "RAW" or roots.mode == SourceMode.RAW_ONLY)]
                eligible = pool_candidates(candidates, records, None)
                if eligible:
                    misses = probe.misses(eligible)
            for unit in window:
                admit(unit, misses)
            if commit_ready():
                continue
            if inbox:
                # Admission full: wait on the head, do not pull discovery
                # into an unbounded inbox. Scanner queue holds the rest.
                commit_ready(wait=True)
                continue
            kind, value = next(events)
            if kind == "tick":
                continue
            if kind == "batch":
                paired = paired_batch(value)
                inbox.extend((key, report, list(to_legacy_assets(report, roots)))
                             for key, report in paired)
                continue
            complete = value

        while pending:
            if should_cancel():
                raise FingerprintCancelled()
            commit_ready(wait=True)

        # Reconcile deferred RAW primaries against the canonical manifest:
        # replaced by a JPG -> never measured; still primary -> score now.
        manifest_assets = {a.asset_id: a for a in to_legacy_assets(complete, roots)}
        order = {a.asset_id: i for i, a in enumerate(complete.assets)}
        held = [manifest_assets[asset.asset_id] for asset in deferred.values()
                if asset.asset_id in manifest_assets and asset.asset_id not in records]
        held.sort(key=lambda a: order[a.asset_id])
        deferred.clear()
        for start in range(0, len(held), cap):
            chunk = held[start:start + cap]
            seqs = []
            misses = (probe.misses(pool_candidates(chunk, records, None))
                      if probe is not None else None)
            for asset in chunk:
                if pool.disabled or not _to_pool(asset, records, misses):
                    seqs.append(None)
                else:
                    seqs.append(pool.submit(asset))
                    submitted += 1
                    timing.perf_count("admitted")
                    max_inflight = max(max_inflight, len(chunk))
            for asset, seq in zip(chunk, seqs):
                scored = None
                while seq is not None:
                    if should_cancel():
                        raise FingerprintCancelled()
                    ready, scored = pool.poll(seq, timeout=0.02)
                    if ready:
                        break
                score(asset, publish=True, scored=scored)
                committed += 1
                timing.perf_count("committed")
                if scene_stream is not None and asset.asset_id in records:
                    scene_stream.add(records[asset.asset_id])
            if scene_stream is not None:
                scene_stream.finalize_ready(records)
        timing.mark("PERF_QUEUE_SUMMARY", submitted=submitted, committed=committed,
                    max_inflight=max_inflight, max_reorder=cap,
                    cancelled=bool(should_cancel()))
        return final_pass(complete)

    continuous = pool is not None and CONTINUOUS_POOL_ENABLED and not warm_manifest
    events = scan_events(scanner or SourceScanner(), roots, options, should_cancel, progress_clock,
                         on_discovery_complete=on_discovery_complete,
                         tick_seconds=0.02 if continuous else None)
    try:
        if continuous:
            return pool_loop(events)
        for kind, value in events:
            if kind == "batch":
                paired = paired_batch(value)
                if warm_manifest:
                    continue
                if pool is not None and not pool.disabled:
                    batch_assets=[(key,report,list(to_legacy_assets(report,roots))) for key,report in paired]
                    batch_items=[a for _,_,items in batch_assets for a in items]
                    misses=(probe.misses(pool_candidates(batch_items,records,None))
                            if probe is not None else None)
                    flat=pool_candidates(batch_items,records,misses)
                    scored_iter=pool.score_batch(flat)
                    try:
                        for key,report,items in batch_assets:
                            for asset,scored in route_scored(items,records,misses,scored_iter):
                                stable=asset.media_type!="RAW" or roots.mode==SourceMode.RAW_ONLY
                                score(asset,publish=stable,scored=scored)
                            primary_ids={a.asset_id for a in report.assets}
                            for member in by_stem[key]:
                                if member.media_type=="RAW" and member.asset_id not in primary_ids:
                                    records.pop(member.asset_id,None)
                                    samples.pop(member.asset_id,None)
                                    if scene_stream is not None:
                                        scene_stream.discard(member.asset_id)
                            if scene_stream is not None:
                                for asset in report.assets:
                                    if asset.asset_id in records:
                                        scene_stream.add(records[asset.asset_id])
                        if scene_stream is not None:
                            scene_stream.finalize_ready(records)
                    finally:scored_iter.close()
                elif cold_prep:
                    batch_assets=[(key,report,list(to_legacy_assets(report,roots))) for key,report in paired]
                    flat=[asset for _,_,items in batch_assets for asset in items]
                    prepared_iter=ordered_prepared(flat,lambda a:a.asset_id not in records
                                                   and not a.pair_conflict,should_cancel,strategy=strategy)
                    try:
                        for key, report, items in batch_assets:
                            for asset in items:
                                current, prepared=next(prepared_iter)
                                if current is not asset:
                                    raise RuntimeError("PREFETCH_ORDER_MISMATCH")
                                # Keep RAW-first candidates until canonical family is known.
                                stable = asset.media_type != "RAW" or roots.mode == SourceMode.RAW_ONLY
                                score(asset, publish=stable, prepared=prepared)
                                prepared=None
                            primary_ids = {a.asset_id for a in report.assets}
                            for member in by_stem[key]:
                                if member.media_type == "RAW" and member.asset_id not in primary_ids:
                                    records.pop(member.asset_id, None)
                                    samples.pop(member.asset_id, None)
                    finally:
                        prepared_iter.close()
                else:
                    for key, report in paired:
                        for asset in to_legacy_assets(report, roots):
                            # In JPG+RAW a RAW discovered first may belong to a JPG
                            # yet to arrive. Keep the physical candidate until the
                            # canonical manifest establishes its review identity.
                            stable = asset.media_type != "RAW" or roots.mode == SourceMode.RAW_ONLY
                            score(asset, publish=stable)
                        # Once the preferred JPG exists the unpaired RAW evidence can be
                        # released. The original file remains a fingerprinted companion.
                        primary_ids = {a.asset_id for a in report.assets}
                        for member in by_stem[key]:
                            if member.media_type == "RAW" and member.asset_id not in primary_ids:
                                records.pop(member.asset_id, None)
                                samples.pop(member.asset_id, None)
            else:
                return final_pass(value)
    except FingerprintCancelled:
        return []
    finally:
        if probe is not None and hasattr(probe, "close"):
            probe.close()
        if pool is not None:
            # v11.18 PD-11: stop latency witness (lane count and close time only).
            from time import perf_counter
            from ..diagnostics import timing
            lanes, started = len(getattr(pool, "lanes", ()) or ()), perf_counter()
            pool.close()
            timing.mark("ANALYSIS_POOL_CLOSE", lanes=lanes, cancelled=bool(should_cancel()),
                        elapsed_ms=round((perf_counter() - started) * 1000, 1))
        events.close()
    return []


def analyze_stream(roots, settings, **kwargs):
    """Public entry: PR-00 perf counters wrap the run, summary at close.

    Counters are aggregate-only (no paths); with no timing log configured
    the summary marks are no-ops and behavior is unchanged.
    """
    from ..diagnostics import timing

    if timing.current_perf_counters() is not None:
        return _analyze_stream(roots, settings, **kwargs)
    with timing.perf_run() as counters:
        try:
            return _analyze_stream(roots, settings, **kwargs)
        finally:
            snapshot = counters.snapshot()
            purposes = sorted({k.split("purpose=")[-1] for k in snapshot
                               if k.startswith("hash_calls|")})
            for purpose in purposes:
                timing.mark("PERF_SOURCE_READ", purpose=purpose,
                            hash_calls=snapshot.get(f"hash_calls|purpose={purpose}", 0),
                            logical_bytes=snapshot.get(f"logical_bytes|purpose={purpose}", 0))
            timing.mark("PERF_COUNTERS", counters=snapshot)
