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
