"""PR-00: opt-in perf counters, capture whitelist, parity comparator (non-Qt).

Counters must be a no-op when off, must never log paths, and the comparator
must compare business state only (timing/PID/optimizer diagnostics excluded).
"""
from types import SimpleNamespace

from otis_culling.diagnostics import timing


def test_perf_count_is_noop_when_off():
    assert timing.current_perf_counters() is None
    timing.perf_count("hash_calls", purpose="pre")  # must not raise or record
    assert timing.current_perf_counters() is None


def test_perf_counters_aggregate_by_dimensions():
    with timing.perf_run() as counters:
        timing.perf_count("hash_calls", purpose="pre")
        timing.perf_count("hash_calls", purpose="pre")
        timing.perf_count("logical_bytes", 100, purpose="pre")
        timing.perf_count("hash_calls", purpose="probe")
        snap = counters.snapshot()
    assert snap["hash_calls|purpose=pre"] == 2
    assert snap["logical_bytes|purpose=pre"] == 100
    assert snap["hash_calls|purpose=probe"] == 1
    assert timing.current_perf_counters() is None


def test_perf_run_is_reentrant():
    with timing.perf_run() as outer:
        with timing.perf_run() as inner:
            assert inner is outer
            timing.perf_count("submitted")
        timing.perf_count("submitted")
    assert outer.snapshot()["submitted"] == 2


def test_capture_whitelist_keeps_perf_fields_drops_paths():
    with timing.capture_events() as events:
        timing.mark("PERF_SOURCE_READ", purpose="probe", hash_calls=3,
                    logical_bytes=999, path="/secret/photo.jpg", asset_id="a1")
    assert events == [("PERF_SOURCE_READ",
                       {"purpose": "probe", "hash_calls": 3, "logical_bytes": 999})]


def test_fingerprint_hash_is_counted_by_purpose(tmp_path):
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    photo = tmp_path / "DSC00001.JPG"
    photo.write_bytes(b"x" * 12345)
    before = photo.read_bytes()
    with timing.perf_run() as counters:
        result = capture_source_fingerprints((photo,), purpose="pre")
    snap = counters.snapshot()
    assert snap["hash_calls|purpose=pre"] == 1
    assert snap["logical_bytes|purpose=pre"] == 12345
    assert result[str(photo)]["size_bytes"] == 12345
    assert photo.read_bytes() == before  # source read-only


def _row(asset_id, **over):
    row = SimpleNamespace(
        asset=SimpleNamespace(asset_id=asset_id, path=f"/src/{asset_id}.JPG",
                              companions=(), media_type="JPG", pair_conflict=False),
        decision=SimpleNamespace(issues={"BLUR"}, auto_keep=False, override=None,
                                 reason_codes=["BLUR"], machine_rank=2, group_id="g1"),
        status="OK", eye_status="OPEN", face_count=1, sharpness=12.5,
        phash=b"\x01" * 32, thumbnail_png=b"png-bytes",
        face_evidence={"worker_pid": 111, "elapsed_ms": 5.0, "eye": "OPEN"},
        quality_evidence={"motion_blur": {"score": 0.5}},
        diagnostics=[], source_fingerprints={"/src/a.JPG": {"sha256": "abc"}},
    )
    for key, value in over.items():
        setattr(row, key, value)
    return row


def test_business_snapshot_ignores_volatile_fields():
    from otis_culling.diagnostics.parity import business_snapshot, diff_snapshots

    a = business_snapshot([_row("a1"), _row("a2")])
    b = business_snapshot([_row("a2", face_evidence={"worker_pid": 999,
                                                     "elapsed_ms": 77.0, "eye": "OPEN"}),
                           _row("a1")])
    assert diff_snapshots(a, b) == []


def test_business_snapshot_detects_decision_difference():
    from otis_culling.diagnostics.parity import business_snapshot, diff_snapshots

    a = business_snapshot([_row("a1")])
    changed = _row("a1")
    changed.decision = SimpleNamespace(issues=set(), auto_keep=True, override=None,
                                       reason_codes=[], machine_rank=1, group_id="g1")
    b = business_snapshot([changed])
    diffs = diff_snapshots(a, b)
    assert diffs and all(d[0] == "a1" for d in diffs)
    assert any("decision" in d[1] for d in diffs)
