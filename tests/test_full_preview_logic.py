"""Non-Qt contract tests for V11.4 full-preview (tier T2) logic.

Covers only the pure decision functions and the raster decode boundary
on a tiny synthetic JPEG. No QApplication, no GUI, no owner photos.
"""
from types import SimpleNamespace

from PIL import Image

from otis_culling.media.full_preview import (
    MAX_PIXELS, cap_dimensions, choose_raw_source, decode_full_frame,
    needs_full_frame, required_side, true_zoom_percent,
)


def test_cap_dimensions_never_upscales():
    assert cap_dimensions(7000, 4667) == (7000, 4667)
    assert cap_dimensions(100, 50, max_pixels=10000) == (100, 50)


def test_cap_dimensions_scales_to_budget():
    w, h = cap_dimensions(10000, 10000, max_pixels=25_000_000)
    assert w * h <= 25_000_000
    assert (w, h) == (5000, 5000)


def test_cap_dimensions_keeps_unknown_sizes():
    assert cap_dimensions(0, 0) == (0, 0)
    assert cap_dimensions(-3, 10) == (-3, 10)


def test_required_side_is_capped_long_side():
    assert required_side((7000, 4667)) == 7000
    assert required_side((20000, 20000)) * required_side((20000, 20000)) <= MAX_PIXELS + 20000


def test_needs_full_frame_only_when_upscaling():
    original = (7000, 4667)
    assert needs_full_frame(1600, original, 2000) is True
    assert needs_full_frame(1600, original, 1200) is False
    assert needs_full_frame(7000, original, 8000) is False
    assert needs_full_frame(0, original, 2000) is False


def test_true_zoom_percent_uses_original():
    assert true_zoom_percent(3500, 7000) == 50
    assert true_zoom_percent(7000, 7000) == 100
    assert true_zoom_percent(100, 0) is None
    assert true_zoom_percent(100, None) is None


def test_choose_raw_source_prefers_embedded_unless_smaller():
    assert choose_raw_source((7008, 4672), (7008, 4672)) == "embedded"
    assert choose_raw_source((1600, 1200), (7008, 4672)) == "sensor"
    assert choose_raw_source((1600, 1200), (0, 0)) == "embedded"


def _asset(path, media_type="JPG", width=64, height=48):
    return SimpleNamespace(path=path, media_type=media_type, width=width, height=height)


def test_decode_full_frame_jpeg_fixture(tmp_path):
    path = tmp_path / "fixture.jpg"
    Image.new("RGB", (64, 48), (200, 30, 30)).save(path, quality=95)
    frame, diagnostic = decode_full_frame(_asset(path))
    assert diagnostic is None
    assert not frame.isNull()
    assert (frame.width(), frame.height()) == (64, 48)


def test_decode_full_frame_respects_pre_cancel(tmp_path):
    path = tmp_path / "fixture.jpg"
    Image.new("RGB", (64, 48)).save(path)
    cancel = SimpleNamespace(is_cancelled=lambda: True)
    frame, diagnostic = decode_full_frame(_asset(path), cancel=cancel)
    assert frame.isNull()
    assert diagnostic == "CANCELLED"


def test_decode_full_frame_missing_file(tmp_path):
    frame, diagnostic = decode_full_frame(_asset(tmp_path / "nope.jpg"))
    assert frame.isNull()
    assert diagnostic.startswith("FULL_PREVIEW_UNAVAILABLE:")
