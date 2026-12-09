"""Exercise the real flat enumerator, canonical pairing, fallback and cancellation."""
from dataclasses import asdict
from pathlib import Path
from threading import Event, current_thread, enumerate as threads

from PIL import Image
import pytest

from otis_culling import engine
from otis_culling.core import CullingSettings
from otis_culling.sources import scanner
from otis_culling.sources.compat import to_legacy_assets
from otis_culling.workflows.stream_analysis import analyze_stream, source_roots


def jpeg(path, intensity=85):
    Image.new("RGB", (80, 64), (intensity, 90, 110)).save(path)


def opts(mode="JPG_PLUS_RAW", recursive=True):
    return CullingSettings(workflow_version=3, source_mode=mode, recursive_scan=recursive,
                           duplicate_sensitivity=0)


class Entries:
    def __init__(self, iterator):
        self.iterator = iterator

    def __enter__(self):
        return self.iterator

    def __exit__(self, *args):
        self.iterator.close()


def project(rows):
    return [(asdict(r.asset), asdict(r.decision), r.source_fingerprints, r.phash, r.status)
            for r in rows]


def test_flat_directory_delivers_review_before_enumeration_completes(tmp_path, monkeypatch):
    for n in range(20):
        jpeg(tmp_path / f"{n}.jpg")
    real = scanner.os.scandir
    got_review = Event()
    gate_seen = Event()

    def hold_directory(path):
        if Path(path) != tmp_path or current_thread().name != "OTIS source enumeration":
            return real(path)

        def iterate():
            with real(path) as entries:
                for i, entry in enumerate(entries):
                    if i == 1:
                        gate_seen.set()
                        assert got_review.wait(10), "scan waited for full flat directory"
                    yield entry
        return Entries(iterate())

    monkeypatch.setattr(scanner.os, "scandir", hold_directory)
    roots = source_roots(tmp_path, None, "JPG_PLUS_RAW")
    manifest = []
    early = []
    def on_photo(record, *_):
        if not got_review.is_set():
            early.append(record.asset.asset_id)
            assert record.status == "OK" and not manifest
            got_review.set()

    rows = analyze_stream(roots, opts(), on_photo=on_photo,
                          on_manifest=lambda assets, diagnostics: manifest.extend(assets))
    assert gate_seen.is_set() and len(rows) == len(manifest) == 20
    assert early[0] in {r.asset.asset_id for r in rows}
    assert project(rows) == project(engine.analyze_folder(tmp_path, opts()))


@pytest.mark.parametrize("mode", ["JPG_PLUS_RAW", "RAW_ONLY"])
def test_companion_permutations_match_whole_manifest_without_reinference(tmp_path, monkeypatch, mode):
    jpg = tmp_path / "jpg"
    raw = tmp_path / "raw"
    jpg.mkdir()
    raw.mkdir()
    jpeg(jpg / "frame.jpg")
    (raw / "frame.CR3").write_bytes(b"synthetic raw")
    (raw / "frame.xmp").write_text("sidecar")
    roots = source_roots(jpg, raw, mode)
    parts = []
    report = scanner.SourceScanner().scan(roots, scanner.ScanOptions(exact_case_ids=True),
                                          on_batch=parts.extend)
    # A deterministic RAW decoder fixture isolates ordering from optional camera codecs.
    import numpy as np
    real = engine.load_rgb
    calls = []
    def decode(path):
        calls.append(path)
        return np.full((64, 80, 3), 100, dtype=np.uint8) if path.suffix == ".CR3" else real(path)
    monkeypatch.setattr(engine, "load_rgb", decode)
    reference = engine.analyze_folder(jpg, opts(mode), assets_override=to_legacy_assets(report, roots))
    for order in (parts, parts[::-1], [parts[1], parts[0], parts[2]]):
        class Reordered:
            def scan(self, roots, options, token, *, on_batch):
                for p in order:
                    on_batch((p,))
                return report
        received = []
        calls.clear()
        records = analyze_stream(roots, opts(mode), scanner=Reordered(),
                                 on_photo=lambda r, *_: received.append(r.asset.asset_id))
        assert project(records) == project(reference)
        assert set(received) == {reference[0].asset.asset_id}
        assert calls.count(reference[0].asset.path) == 1


def test_bytes_changed_after_first_score_remeasures_only_changed_photo(tmp_path, monkeypatch):
    first, other = tmp_path / "one.jpg", tmp_path / "two.jpg"
    jpeg(first)
    jpeg(other)
    real = engine.load_rgb
    counted = []
    def read(path):
        counted.append(path)
        return real(path)
    monkeypatch.setattr(engine, "load_rgb", read)
    roots = source_roots(tmp_path, None, "JPG_PLUS_RAW")
    rows = analyze_stream(roots, opts(), on_manifest=lambda *_: jpeg(first, 220))
    assert counted.count(first) == 2 and counted.count(other) == 1
    assert project(rows) == project(engine.analyze_folder(tmp_path, opts()))


def test_copied_image_recovers_without_decoding_successful_neighbors_twice(tmp_path):
    broken = tmp_path / "copy.jpg"
    broken.write_bytes(b"partial")
    jpeg(tmp_path / "ready.jpg")
    jpeg(tmp_path / "nested.jpg")
    roots = source_roots(tmp_path, None, "JPG_PLUS_RAW")
    seen = []
    def complete_copy(rec, *_):
        if rec.asset.path == broken:
            seen.append(rec.status)
            if rec.status == "UNREADABLE":
                jpeg(broken)
    rows = analyze_stream(roots, opts(), on_photo=complete_copy)
    assert seen == ["UNREADABLE", "OK"]
    assert all(r.status == "OK" for r in rows)


def test_recursive_scope_and_cancel_release_enumerator(tmp_path):
    jpeg(tmp_path / "root.jpg")
    sub = tmp_path / "nested"
    sub.mkdir()
    for n in range(30):
        jpeg(sub / f"{n}.jpg")
    roots = source_roots(tmp_path, None, "JPG_PLUS_RAW")
    assert len(analyze_stream(roots, opts(recursive=False))) == 1
    stop = Event()
    assert not analyze_stream(roots, opts(), should_cancel=stop.is_set,
                              on_photo=lambda *_: stop.set())
    assert all(t.name != "OTIS source enumeration" for t in threads())


def test_duplicate_stems_need_explicit_review_and_keep_physical_ids(tmp_path):
    from otis_culling.core import review_outcome
    jpeg(tmp_path / "frame.jpg")
    jpeg(tmp_path / "frame.jpeg")
    (tmp_path / "frame.xmp").write_text("unassigned")
    roots = source_roots(tmp_path, None, "JPG_PLUS_RAW")
    rows = analyze_stream(roots, opts())
    assert project(rows) == project(engine.analyze_folder(tmp_path, opts()))
    assert len({r.asset.asset_id for r in rows}) == 2
    for row in rows:
        assert row.asset.pair_conflict and not row.asset.companions
        assert review_outcome(row.status, row.decision) is None
        row.decision.set_manual(True)
        assert review_outcome(row.status, row.decision) is True
