"""A saved refilter or manual merge must use the current physical families."""
from dataclasses import replace

from PIL import Image
import pytest

from otis_culling.app import MainWindow
from otis_culling.core import PhotoDecision
from otis_culling.engine import PhotoAnalysis
from otis_culling.models import health
from otis_culling.sources.compat import to_legacy_assets
from otis_culling.sources.fingerprints import capture_source_fingerprints
from otis_culling.sources.scanner import ScanOptions, SourceScanner
from otis_culling.workflows.stream_analysis import source_roots


@pytest.fixture
def saved_album(qtbot, tmp_path, monkeypatch):
    jpg, raw = tmp_path / "jpg", tmp_path / "raw"
    for root in (jpg, raw):
        (root / "event").mkdir(parents=True)
    for stem in ("A", "B", "C"):
        Image.new("RGB", (40, 32), "blue").save(jpg / "event" / f"{stem}.jpg")
    (raw / "event" / "B.xmp").write_bytes(b"original sidecar")
    mode = "JPG_PLUS_RAW"
    roots = source_roots(jpg, raw, mode)
    report = SourceScanner().scan(roots, ScanOptions(exact_case_ids=True))
    rows = [
        PhotoAnalysis(asset, PhotoDecision(asset.asset_id, auto_keep=True),
                      status="OK", workflow_version=3,
                      source_fingerprints=capture_source_fingerprints((asset.path, *asset.companions)))
        for asset in to_legacy_assets(report, roots)
    ]
    window = MainWindow(data_dir=tmp_path / "profile", workflow_version=3)
    qtbot.addWidget(window)
    window.source_folder, window.raw_folder = jpg, raw
    window.settings = replace(window.settings, source_mode=mode, recursive_scan=True)
    entry = window.session_catalog.record_run(jpg, raw, source_mode=mode, records=rows,
                                              settings=window.settings)
    window._active_catalog_run_id = entry.run_id
    window.analysis_finished = True
    window.model.replace(rows)
    monkeypatch.setattr(health, "check_model_health", lambda *args, **kwargs: [])
    return window, entry.run_id, {row.asset.path.stem: row.asset.asset_id for row in rows}


@pytest.mark.parametrize("addition", ["jpg-sidecar", "raw-companion", "raw-conflict"])
def test_refilter_refuses_changed_family_without_committing(saved_album, addition):
    window, run_id, _ = saved_album
    before = window.session_catalog.load_run_snapshot(run_id)
    jpg_event = window.source_folder / "event"
    raw_event = window.raw_folder / "event"
    paths = {
        "jpg-sidecar": [jpg_event / "A.xmp"],
        "raw-companion": [raw_event / "A.CR3"],
        # Two new RAWs leave A.jpg standalone but turn it into a conflict.
        "raw-conflict": [raw_event / "A.CR3", raw_event / "A.NEF"],
    }[addition]
    for path in paths:
        path.write_bytes(b"synthetic companion")
    files = [*jpg_event.iterdir(), *raw_event.iterdir()]
    fingerprints = capture_source_fingerprints(files)

    assert window.refilter_saved_run() is False
    assert window.session_catalog.load_run_snapshot(run_id) == before
    assert capture_source_fingerprints(files) == fingerprints


def test_unchanged_family_refilters_with_sidecars_in_separate_roots(saved_album):
    window, run_id, ids = saved_album
    before = window.model.find(ids["B"])
    assert before.asset.companions == (window.raw_folder / "event" / "B.xmp",)
    # Same stem in a different relative directory is a different family.
    other = window.raw_folder / "other"
    other.mkdir()
    (other / "B.xmp").write_bytes(b"unrelated sidecar")

    assert window.refilter_saved_run() is True
    after = next(row for row in window.session_catalog.load_run(run_id) if row.asset.asset_id == ids["B"])
    assert after.decision.revision == before.decision.revision + 1
    assert after.source_fingerprints == before.source_fingerprints


def test_manual_pair_validates_only_requested_families_before_pinning(saved_album):
    window, run_id, ids = saved_album
    before = window.session_catalog.load_run_snapshot(run_id)
    (window.raw_folder / "event" / "A.xmp").write_bytes(b"late sidecar")

    assert window.keep_pair_as_merge_sources(ids["A"], ids["B"]) == 0
    assert window.session_catalog.load_run_snapshot(run_id) == before
    assert window.undo_review() == 0
    assert window.keep_pair_as_merge_sources(ids["B"], ids["C"]) == 2
