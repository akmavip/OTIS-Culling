"""RAW-only optimisation contracts (exact pixels, exact verification)."""
import io

import numpy as np
from PIL import Image

from otis_culling.engine import _make_thumbnail


def test_thumbnail_png_pixels_identical_without_optimize():
    rng = np.random.default_rng(3)
    rgb = rng.integers(0, 255, (1067, 1600, 3), dtype=np.uint8)
    png = _make_thumbnail(rgb)
    with Image.open(io.BytesIO(png)) as decoded:
        pixels = np.asarray(decoded)
    reference = Image.fromarray(rgb)
    reference.thumbnail((450, 450), Image.Resampling.LANCZOS)
    assert np.array_equal(pixels, np.asarray(reference))
    # Fast compression: bytes grow modestly, pixels never change.
    stream = io.BytesIO()
    reference.save(stream, format="PNG", optimize=True)
    assert len(png) < len(stream.getvalue()) * 1.3


def test_verified_fingerprints_skip_duplicate_pre_hash(tmp_path, monkeypatch):
    from otis_culling import engine
    from otis_culling.core import CullingSettings, PhotoAsset
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    photo = tmp_path / "a.jpg"
    Image.new("RGB", (320, 240), (120, 90, 60)).save(photo)
    asset = PhotoAsset(asset_id="a", path=photo, root=tmp_path,
                       relative_path="a.jpg", media_type="JPG")
    verified = capture_source_fingerprints((photo,))
    purposes = []
    real = engine.capture_source_fingerprints

    def counted(paths, should_cancel=None, *, purpose="unspecified"):
        purposes.append(purpose)
        return real(paths, should_cancel, purpose=purpose)

    monkeypatch.setattr(engine, "capture_source_fingerprints", counted)
    row = engine.analyze_asset(
        asset, CullingSettings(workflow_version=3), force_cold=True,
        verified_fingerprints=verified)
    assert row.status == "OK"
    assert "pre" not in purposes, "final-pass hash must not be repeated"
    assert row.source_fingerprints == verified


def test_verified_fingerprints_family_mismatch_falls_back(tmp_path, monkeypatch):
    from otis_culling import engine
    from otis_culling.core import CullingSettings, PhotoAsset

    photo = tmp_path / "a.jpg"
    Image.new("RGB", (320, 240), (120, 90, 60)).save(photo)
    asset = PhotoAsset(asset_id="a", path=photo, root=tmp_path,
                       relative_path="a.jpg", media_type="JPG")
    purposes = []
    real = engine.capture_source_fingerprints

    def counted(paths, should_cancel=None, *, purpose="unspecified"):
        purposes.append(purpose)
        return real(paths, should_cancel, purpose=purpose)

    monkeypatch.setattr(engine, "capture_source_fingerprints", counted)
    row = engine.analyze_asset(
        asset, CullingSettings(workflow_version=3), force_cold=True,
        verified_fingerprints={"someone-else": {}})
    assert row.status == "OK"
    assert "pre" in purposes, "mismatched token must never be trusted"


def test_parallel_final_fingerprints_order_and_errors(tmp_path):
    from types import SimpleNamespace

    from otis_culling.workflows.stream_analysis import _parallel_final_fingerprints

    assets = []
    for i in range(6):
        photo = tmp_path / f"{i}.jpg"
        Image.new("RGB", (64, 48), (i * 30, 90, 60)).save(photo)
        assets.append(SimpleNamespace(asset_id=str(i), path=photo, companions=()))
    missing = SimpleNamespace(asset_id="missing", path=tmp_path / "nope.jpg",
                              companions=())
    from otis_culling.diagnostics import timing
    with timing.perf_run() as counters:
        result = _parallel_final_fingerprints([*assets, missing], workers=3,
                                             should_cancel=lambda: False)
    assert counters.snapshot()["hash_calls|purpose=final"] == 6
    assert [result[str(i)][str(assets[i].path)]["size_bytes"] > 0 for i in range(6)]
    assert result["missing"] is None, "capture error falls back to sequential score"
