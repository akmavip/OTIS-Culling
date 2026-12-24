"""PR-04: preview/frame reuse without changing pixel contracts (non-Qt).

gray900 is computed once per asset and shared by pHash + sharpness with
exact parity; an eligible full-res frame is decoded at most once per
lease, and a failed lease attempt never triggers a second unguarded
full decode outside the lease.
"""
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from otis_culling.analysis import compute_phash256, global_sharpness, grayscale_900


def _rgb():
    rng = np.random.default_rng(7)
    return rng.integers(0, 255, (900, 1200, 3), dtype=np.uint8)


def test_shared_gray900_exact_parity():
    rgb = _rgb()
    gray = grayscale_900(rgb)
    assert compute_phash256(rgb, gray=gray) == compute_phash256(rgb)
    assert global_sharpness(rgb, gray=gray) == global_sharpness(rgb)


def test_engine_computes_gray900_once_per_asset(tmp_path, monkeypatch):
    from otis_culling import engine
    from otis_culling.core import CullingSettings, PhotoAsset

    photo = tmp_path / "a.jpg"
    Image.new("RGB", (320, 240), (120, 90, 60)).save(photo)
    asset = PhotoAsset(asset_id="a", path=photo, root=tmp_path,
                       relative_path="a.jpg", media_type="JPG")
    calls = []
    real = engine.grayscale_900

    def counted(rgb):
        calls.append(rgb.shape)
        return real(rgb)

    monkeypatch.setattr(engine, "grayscale_900", counted)
    row = engine.analyze_asset(asset, CullingSettings(workflow_version=3),
                               force_cold=True)
    assert row.status == "OK"
    assert len(calls) == 1, f"gray900 computed {len(calls)} times for one asset"


def test_frame_lease_decodes_once_and_reuses(tmp_path):
    from otis_culling.media.analysis_frame_v3 import FrameLease
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    photo = tmp_path / "a.jpg"
    Image.new("RGB", (64, 48)).save(photo)
    fingerprint = capture_source_fingerprints((photo,))[str(photo)]
    calls = []

    def loader(path, max_side=0):
        calls.append(path)
        return np.zeros((48, 64, 3), dtype=np.uint8)

    lease = FrameLease((photo, fingerprint), None, loader)
    first = lease.get(photo)
    assert lease.get(photo) is first
    assert lease.get(photo) is first
    assert len(calls) == 1 and lease.reused == 2
    lease.close()
    assert lease.get(photo) is None


def test_failed_lease_attempt_blocks_second_full_decode(tmp_path, monkeypatch):
    from otis_culling.models import variant_landmarks

    photo = tmp_path / "a.jpg"
    Image.new("RGB", (64, 48)).save(photo)
    record = SimpleNamespace(asset=SimpleNamespace(path=photo))
    lease = SimpleNamespace(raw=False, attempted=True, get=lambda path: None)
    calls = []
    monkeypatch.setattr("otis_culling.analysis.load_rgb",
                        lambda path, max_side=0: calls.append(path))
    with pytest.raises(ValueError):
        variant_landmarks._source_rgb(record, np.zeros((48, 64, 3), dtype=np.uint8),
                                     frame_lease=lease)
    assert calls == [], "attempted lease must not fall back to unguarded decode"


def test_face_source_failed_lease_is_handled(tmp_path):
    from otis_culling.media.analysis_frame_v3 import FrameLease
    from otis_culling.sources.fingerprints import capture_source_fingerprints

    photo = tmp_path / "a.jpg"
    Image.new("RGB", (800, 600)).save(photo)
    fingerprint = capture_source_fingerprints((photo,))[str(photo)]

    def loader(path, max_side=0):
        raise OSError("decode failed")

    lease = FrameLease((photo, fingerprint), None, loader)
    preview = np.zeros((300, 400, 3), dtype=np.uint8)
    source, handled = lease.face_source(photo, preview)
    assert source is None and handled is True
    assert lease.attempted is True
