# OTIS Performance — Implementation Log

Plan: `OTIS_Performance_Implementation_Plan.md` (owner approved 2026-12-24,
scope for this round: PR-00 → PR-04; PR-05/06 evidence-driven later,
PR-07 GPU needs separate approval).
Baseline: `main` @ `248d1e3` of https://github.com/akmavip/OTIS-Culling,
branch `perf/pr00-pr04`, implemented and tested on Muse's VM only.
Nothing here is pushed to the real repo; owner decides after this report.

Preflight findings (verified in code, 2026-12-24):

- Repo has `SPEC/01`–`SPEC/06` and `README.md`, but **no `AGENTS.md` and
  no `docs/engineering-contract/`**, although SPEC/05 §9 references both.
  Per plan §2 nothing was fabricated: work follows the plan + SPEC as-is,
  and this log lives at the plan's proposed path.
- Already present (SKIP, do not rebuild): async dispatcher + reorder cap
  24 + lane hysteresis + witness/seed (`performance/analysis_pool.py`),
  native threads = 1 per lane, `FrameLease` lazy full frame, cache probe
  with coordinator-owned SQLite checks, embedded-preview-first decode,
  scene streaming, checkpoint/raw-observation stores.
- Confirmed gaps vs plan: coordinator drains each scanner batch before
  feeding the next (`workflows/stream_analysis.py`); RAW-first provisional
  is scored then discarded when a JPG arrives; cache probe hashes even
  when the observation store is empty and creates an executor per batch;
  probe fingerprints are discarded (untyped result); `_target()` re-reads
  media headers for every pending asset; spike admission assumes k=2
  concurrent spikes with no gate enforcing it; `grayscale_900` is computed
  twice per asset (pHash + sharpness) and again per face ROI.
- Test manifest for this round (exact non-Qt selectors only, per
  SPEC/05 §7.1; no full pytest, no Qt, no real-album benchmark, no build):
  existing `tests/test_analysis_pool_logic.py`,
  `tests/test_lane_planner_logic.py`, `tests/test_ordinary_lanes_logic.py`,
  plus new `tests/test_perf_*_logic.py` contract tests per PR and the
  exact existing selectors named in each PR entry below.
  Baseline before changes: 25 passed (pool + lane planner + ordinary).

Hash call-site inventory (plan PR-03 §8.1, verified by grep 2026-12-24):
`capture_source_fingerprints` / `source_matches_saved` callers and purpose:

| Call site | Purpose label | Freshness boundary |
|---|---|---|
| `engine.analyze_asset` pre-hash | `pre` | bind measurement to family bytes |
| `engine.analyze_asset` post-hash | `post` | detect change during inference |
| `engine` cache-restore verify | `cache_restore` | replay evidence vs current family |
| `engine` direct-thumbnail verify | `thumbnail` | before caching direct 450px blob |
| `performance/cache_probe` | `probe` | advisory hit/miss routing only |
| `workflows/adaptive_prefetch` before/after | `prefetch_before`/`prefetch_after` | prepared RGB binding |
| `media/analysis_frame_v3` before/after | `full_lease_before`/`full_lease_after` | full-frame binding |
| `workflows/stream_analysis` final pass (via engine) | `pre`/`post` | canonical family verification |
| `workflows/reclassification_evidence.source_matches_saved` | `verify` (caller-set) | refilter/selector freshness |
| transfer/COPY, session catalog, review locks, merge review | unchanged | separate authority, not touched |

## PR-00 — Guardrails and observability

Status: DONE on VM branch (pending owner review).

- `diagnostics/timing.py`: thread-safe `PerfCounters`, reentrant
  `perf_run()`, `perf_count()` no-op when off; inside a lane capture scope
  counts ride back as `PERF_COUNT` and are folded by the coordinator.
  Capture whitelist extended with perf summary fields; paths/asset IDs
  still never cross.
- `sources/fingerprints.py`: `purpose=` label; counts `hash_calls` and
  logical bytes actually read per purpose. Verification unchanged.
  Purpose labels wired at engine pre/post/cache-restore/thumbnail, probe,
  prefetch before/after, full-lease before/after, `source_matches_saved`.
- Counters also for `decode_calls` (raw/raster × preview/full),
  raw-observation `cache_lookup` hit/miss, checkpoint `db_writes`.
- `analyze_stream` wraps the run in `perf_run()` and emits
  `PERF_SOURCE_READ` per purpose + `PERF_COUNTERS` snapshot at close;
  no timing log configured ⇒ marks are no-ops, behavior unchanged.
- `diagnostics/parity.py`: `business_snapshot()` / `diff_snapshots()`
  per-asset comparator, volatile keys (timing/PID) excluded.
- Tests (TDD, red first): `tests/test_perf_guardrails_logic.py` 7 passed;
  with pool + ordinary selectors 21 passed. No benchmark, no Qt.
- Rollback: revert this commit; counters are opt-in and additive.

## PR-01 — Continuous scheduler across batches

Status: DONE on VM branch (pending owner review).

- `OrderedAnalysisPool.submit/poll/abandon`: sequence identity per asset,
  non-blocking poll, stale abandonment; `score_batch()` is now a
  compatibility wrapper over submit/poll with identical ordering and
  serial-fallback semantics. Disabled/closed pool polls as `None`.
- `scan_events(..., tick_seconds=)`: optional tick so the coordinator can
  commit ready results while discovery is slow; default contract unchanged.
- Continuous coordinator in `analyze_stream` (rollback flag
  `CONTINUOUS_POOL_ENABLED=False` restores the per-batch drain): batches
  admitted as discovered, bounded by `REORDER_CAP` (24)
  submitted-not-committed; commits strictly in discovery order; cache
  hits/conflicts commit serially while lanes score admitted misses;
  lane failure falls back to serial per asset; cancel returns `[]` and
  closes the pool; `PERF_QUEUE_SUMMARY` emitted at drain.
- RAW-first primaries in JPG+RAW mode are deferred instead of measured
  then discarded: a later JPG replaces them at zero inference cost, a
  true RAW-only asset is submitted to the pool after manifest closure.
  Companion-only touches of a scored primary defer family verification
  to the final pass (which still hashes every family).
- Tests (TDD, red first): `tests/test_perf_continuous_logic.py` 7 passed
  (submit/poll out-of-order, fallback, dispatch of batch 3 before slow
  batch-1 head completes at `analyze_stream` level, RAW-first never
  submitted, RAW-only scored after manifest, admission ≤ 24, cancel).
  Regression selectors: pool + ordinary + v3 stream + checkpoint writes
  + raw pairing + scene streaming = 39 passed; 1 Qt selector NOT RUN
  (no PySide6 on VM): `test_window_raw_only_switch_filters_preview_without_touching_sources`.
- Known limit: admission bound is count-based (24); byte-based admission
  is PR-02. Deferred RAW-only assets score after manifest, so an album
  that is mostly RAW in JPG+RAW mode gets its lane work late (correct,
  but watch on owner QA).

## PR-02 — Adaptive lane and I/O admission

Status: DONE on VM branch (pending owner review).

- Already present (SKIP): hard cap 16, physical-cores−2 CPU bound, RAM
  typical/spike planner, witness + lane-profile seed, shrink hysteresis
  with immediate pop on memory pressure, native threads = 1 per lane.
- `media_dimensions()` memoized by (path, size, mtime_ns, media_type),
  bounded 4096 entries: `_target()` no longer re-opens every pending
  header on each admission evaluation. Scheduling only, never identity.
- Spike assumption enforced: pool creates a cross-process token gate
  (`SPIKES_CONCURRENT=2`) passed via `RunStrategy.full_res_gate` to
  `FrameLease`, which holds it only around full-resolution decode and
  stays cancel-responsive while waiting. Planner k=2 is now a bound,
  not a hope (test shows ungated k=16 admits far fewer lanes).
- I/O budget separate from CPU lanes: `io_workers_for(cores)` = 2 on
  small/unknown machines, 4 otherwise (initial per-run cap while media
  class is unknown); lane hash reads acquire `io_gate` per file in
  `capture_source_fingerprints`. Probe/prefetch stay bounded by their
  own worker counts.
- Wait reasons counted (`idle_reason=no_idle_lane`, reorder
  backpressure event already existed); `PERF_LANE_SUMMARY` at pool close
  with submitted/completed/stale/max_inflight/workers_io/fallback reason.
- Tests (TDD, red first): `tests/test_perf_adaptive_logic.py` 6 passed;
  with lane planner + pool + continuous selectors 31 passed.
- Risk for owner QA: semaphore objects travel to spawned lanes inside
  the strategy dataclass; fake-lane tests cannot prove Windows spawn
  pickling — first real pool run on the owner PC is the witness.

## PR-03 — Hash/read reduction (plan 8.1 only)

Status: DONE on VM branch (pending owner review). Plan 8.2 conditional
reuse deliberately NOT implemented: no data-binding proof exists yet
that probe/prepared fingerprints can replace lane pre/post verification
for a mutable source, and the plan forbids weakening that boundary.
Final family verification and transfer hash untouched.

- `AnalysisCheckpointStore.has_any_observation()`: read-only, same
  eligibility filter as `has_observation`, raises on SQL error.
- `CacheProbe`: provably-empty store ⇒ zero probe hashes, all misses,
  `avoided_probe` counter; missing check or SQL error ⇒ old probing
  path (unknown is never treated as empty). Hash executor created once
  per run, closed on cancel/complete (`analyze_stream` finally).
- Typed `ProbeResult` (asset_id, exact family, fingerprints, hit,
  generation, error); `misses()` keeps its old contract on top.
  Fingerprints are retained for a future 8.2 proof, not used as
  authority.
- Hash call-site inventory with purpose labels: see preflight table.
- Tests (TDD, red first): `tests/test_perf_hash_logic.py` 7 passed
  (empty-store zero hash calls, error keeps probing, typed results,
  executor reuse/close, cancel releases threads, real store check);
  with ordinary + continuous selectors 21 passed.

## PR-04 — Preview/frame reuse

Status: DONE on VM branch (pending owner review).

- Already present (SKIP): embedded-preview-first decode, canonical
  1600px frame, analysis thumbnail from that frame (never mixed with
  direct-450), lazy `FrameLease` with before/after fingerprint guard,
  one full decode per lease with reuse counter.
- Shared derived view: `grayscale_900` computed once per asset in
  `engine.analyze_asset` and once per face ROI in `face.py`, passed to
  `compute_phash256`/`global_sharpness` via optional `gray=` (exact
  same array; parity test proves identical pHash/sharpness). Other
  metrics keep their own preprocessing: motion/global-blur use
  different sizes/interpolations, so sharing them would change values.
- No second full decode: a failed *attempted* lease now blocks the
  unguarded fallback decode in `variant_landmarks._source_rgb` and
  reports handled in `FrameLease.face_source`. An unattempted lease
  (incompatible media) keeps the old fallback path.
- No conditional-inference skipping added: face/pose/hand conditions
  unchanged (plan requires separate quality QA for that).
- Tests (TDD, red first): `tests/test_perf_frame_logic.py` 5 passed;
  core + rgb parity + v9 r3 = 24 passed with it; v11 raw + engine
  9 passed. `tests/test_full_preview_logic.py` NOT RUN (Qt import,
  no PySide6 on VM).

## Synthetic performance contracts + parity (final VM gate)

- `tests/test_perf_synthetic_logic.py`: serial reference vs continuous
  pool over the same 17-image source produce identical business state
  per asset (`diff_snapshots == []`; timing keys `*_ms` excluded);
  24 fake 50ms tasks on 3 lanes finish in <60% of the serial floor;
  counter witness shows admitted/committed and hash purposes.
  This is TDD mechanics on fixtures, not an album benchmark.
- SPEC/03 §5.1 and SPEC/05 §7 updated for the new execution behavior.
- Full manifest run on VM: **106 passed, 1 deselected** (Qt selector,
  no PySide6 on VM). AST compile of all changed sources OK.
- NOT RUN, by plan: full pytest, Qt/UI, real-album benchmark, Windows
  build/EXE, GPU (PR-07). Owner GUI + real-run QA still required before
  any of this is production-ready; semaphore spawn pickling and
  RAW-heavy JPG+RAW albums are the named watch items.
- Rollback per PR: revert the single PR commit; PR-01 also has the
  `CONTINUOUS_POOL_ENABLED=False` runtime flag.

## Real-photo benchmark (2026-12-24, VM)

Owner-provided wedding data: 60 JPG originals (664 MB, face-stratified),
24 ARW (911 MB, 19-47 MB each, 0-21 faces), and the same 24 as JPG+RAW
pairs. Alternated old/new, 3 runs each, fresh checkpoint, selector 4.
Medians: JPG60 80.5s -> 79.0s (-1.9%, noise), RAW24 RAW_ONLY
48.5s -> 47.9s (-1.1%, noise), PAIR24 JPG+RAW 51.8s -> 42.5s (-18.0%,
every new run faster than every old run). Decision parity 0 diffs in
all scenarios. VM limits: 2 lanes (4 vCPU), degraded models (LFS
absent), probe path not engaged (no measurement signature). Full
report delivered to owner as OTIS-perf-BENCHMARK.md.

## RAW-only follow-up + corrected benchmark (2026-12-24)

Correction: the first real-photo benchmark ran with dead lanes
(MediaPipe libGLESv2 missing on the VM), so both versions used serial
fallback. After supplying the library, the pool runs for real and all
scenarios were re-measured. RAW-only optimisations added on owner
request, exact pixels/decisions preserved:

- Thumbnail PNG `compress_level=1` instead of `optimize=True`:
  decoded pixels identical, bytes +~14%, encode ~350ms -> ~20ms per
  real thumbnail on the VM.
- RAW embedded-preview decode drops redundant convert/copy after
  exif_transpose (exact pixel parity verified on 24 ARW).
- Final-pass family hash overlapped across families with a bounded
  executor; coordinator decisions stay sequential, full SHA-256 final
  verification unchanged, capture failure falls back to sequential
  score. `analyze_asset(verified_fingerprints=)` honours only an
  exact-family run-local token.

Re-measured medians (pool live, 3 alternated runs each):
JPG60 78.9s -> 66.6s (-15.6%), RAW24 RAW_ONLY 46.8s -> 37.9s
(-19.0%), PAIR24 JPG+RAW 46.1s -> 35.9s (-22.0%). Every new run beat
every old run in all scenarios; decision parity 0 diffs throughout.
113 manifest tests passed, 1 Qt selector deselected (no PySide6).
