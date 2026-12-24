"""PR-00: business-state comparator for reference vs optimized runs.

Serializes the decision-relevant state of analysis records so two runs over
the same immutable source can be diffed per asset (plan invariant 3).
Timing, PID and optimizer diagnostics are volatile and excluded by an
explicit allowlist approach: only named business fields are read, and
volatile keys are stripped recursively from evidence mappings.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

VOLATILE_KEYS = frozenset({
    "elapsed_ms", "worker_pid", "pid", "timing", "queue_wait_ms",
    "reorder_wait_ms", "idle_ms", "busy_ms", "perf", "counters",
})


def _normalize(value):
    if isinstance(value, dict):
        return {str(k): _normalize(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
                if str(k) not in VOLATILE_KEYS and not str(k).endswith("_ms")}
    if isinstance(value, (list, tuple)):
        return [_normalize(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_normalize(v) for v in value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return {"sha256": sha256(bytes(value)).hexdigest(), "bytes": len(value)}
    if isinstance(value, float):
        return value
    return value


def _snapshot_row(row):
    asset = row.asset
    decision = row.decision
    return {
        "asset_id": asset.asset_id,
        "path": str(asset.path),
        "companions": [str(p) for p in asset.companions],
        "media_type": asset.media_type,
        "pair_conflict": bool(asset.pair_conflict),
        "status": row.status,
        "eye_status": row.eye_status,
        "face_count": row.face_count,
        "sharpness": row.sharpness,
        "phash": _normalize(row.phash),
        "thumbnail": _normalize(row.thumbnail_png),
        "decision": {
            "issues": sorted(decision.issues),
            "auto_keep": decision.auto_keep,
            "override": decision.override,
            "reason_codes": list(decision.reason_codes),
            "machine_rank": decision.machine_rank,
            "group_id": decision.group_id,
        },
        "diagnostics": list(row.diagnostics),
        "face_evidence": _normalize(row.face_evidence),
        "quality_evidence": _normalize(row.quality_evidence),
        "source_fingerprints": _normalize(row.source_fingerprints),
    }


def business_snapshot(records):
    """Per-asset business state, keyed and sorted by asset_id."""
    return {row.asset.asset_id: _snapshot_row(row)
            for row in sorted(records, key=lambda r: r.asset.asset_id)}


def diff_snapshots(reference, optimized):
    """[(asset_id, field, reference_value, optimized_value), ...]."""
    diffs = []
    for asset_id in sorted(set(reference) | set(optimized)):
        ref = reference.get(asset_id)
        opt = optimized.get(asset_id)
        if ref is None or opt is None:
            diffs.append((asset_id, "<presence>", ref is not None, opt is not None))
            continue
        for field in sorted(set(ref) | set(opt)):
            if ref.get(field) != opt.get(field):
                diffs.append((asset_id, field, ref.get(field), opt.get(field)))
    return diffs
